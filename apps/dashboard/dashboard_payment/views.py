import logging

from django.contrib import messages
from django.contrib.auth.mixins import PermissionRequiredMixin
from django.db import connection
from django.http import Http404
from django.shortcuts import redirect
from django.urls import reverse, reverse_lazy
from django.utils.decorators import method_decorator
from django.utils.translation import gettext_lazy as _
from django.views import View, generic
from django.views.decorators.debug import sensitive_post_parameters
from oscar.core.loading import get_model

from apps.checkout.gateways import enabled_gateway_slugs
from apps.dashboard.dashboard_payment import services, stats
from apps.dashboard.dashboard_payment.forms import PERIODS, PaymentFilterForm, PaymentMethodForm, parse_period
from apps.payment.crypto import PaymentKeysNotConfigured, SecretDecryptionError
from apps.payment.models import PaypalTransaction

PaymentMethod = get_model('payment', 'PaymentMethod')

audit_logger = logging.getLogger('primzel.audit')

SECRET_POST_FIELDS = ('secret_key', 'signing_secret_key')


class PaymentsPermissionMixin(PermissionRequiredMixin):
    """Active staff with the given permission; everyone else is denied (anonymous users go to login)."""
    permission_required = services.VIEW_PERM

    def has_permission(self):
        return services.user_can(self.request.user, self.permission_required)


class PaymentMethodListView(PaymentsPermissionMixin, generic.ListView):
    permission_required = services.CHANGE_PERM
    template_name = 'oscar/dashboard/payment/payment_methods/payment_method_list.html'
    context_object_name = 'payment_methods'

    def get_queryset(self):
        # Secrets are deferred: the list never needs (or decrypts) them.
        return (PaymentMethod.objects.defer('secret_key', 'signing_secret_key')
                .select_related('payment_gateway').order_by('title', 'pk'))

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['allowed_slugs'] = enabled_gateway_slugs(connection.tenant)
        return ctx


class _PaymentMethodFormMixin(PaymentsPermissionMixin):
    permission_required = services.CHANGE_PERM
    template_name = 'oscar/dashboard/payment/payment_methods/payment_method_form.html'
    form_class = PaymentMethodForm
    success_url = reverse_lazy('dashboard:dashboard_payment:payment-method-list')

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['tenant'] = connection.tenant
        return kwargs

    def form_valid(self, form):
        self.object = services.save_payment_method(self.request.user, form)
        messages.success(self.request, _("Payment method '%s' was saved.") % self.object.title)
        return redirect(self.get_success_url())


@method_decorator(sensitive_post_parameters(*SECRET_POST_FIELDS), name='dispatch')
class PaymentMethodCreateView(_PaymentMethodFormMixin, generic.CreateView):
    extra_context = {'title': _('Add a payment method')}


def _config_unavailable(request, method_id, exc):
    audit_logger.warning('payment_method_audit action=config_unavailable outcome=error method_id=%s user_id=%s schema=%s '
                         'error=%s', method_id, request.user.pk, connection.schema_name, type(exc).__name__)
    messages.error(request, _('Payment configuration is unavailable. Contact support.'))
    return redirect(reverse('dashboard:dashboard_payment:payment-method-list'))


@method_decorator(sensitive_post_parameters(*SECRET_POST_FIELDS), name='dispatch')
class PaymentMethodUpdateView(_PaymentMethodFormMixin, generic.UpdateView):
    extra_context = {'title': _('Edit payment method')}

    def get_queryset(self):
        return PaymentMethod.objects.select_related('payment_gateway')

    def get(self, request, *args, **kwargs):
        return self._guard(super().get, request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        return self._guard(super().post, request, *args, **kwargs)

    def _guard(self, handler, request, *args, **kwargs):
        """Secrets that cannot be decrypted (missing or wrong keys) must not break the page with a 500."""
        try:
            response = handler(request, *args, **kwargs)
            # Template responses render lazily; render here so a decryption failure is caught too.
            if hasattr(response, 'render') and callable(response.render):
                response.render()
            return response
        except (PaymentKeysNotConfigured, SecretDecryptionError) as exc:
            return _config_unavailable(request, kwargs.get('pk'), exc)


class PaymentMethodToggleView(PaymentsPermissionMixin, View):
    permission_required = services.CHANGE_PERM
    http_method_names = ['post']

    def post(self, request, pk):
        active = request.POST.get('active') == '1'
        try:
            method = services.set_active(request.user, pk, active)
        except PaymentMethod.DoesNotExist:
            raise Http404
        except services.GatewayNotAllowed:
            messages.error(request, _("This payment method's gateway is not included in your plan."))
        except services.CurrencyNotSupported:
            messages.error(request, _("This payment method's gateway can't take your store's currency."))
        except (PaymentKeysNotConfigured, SecretDecryptionError) as exc:
            return _config_unavailable(request, pk, exc)
        else:
            if active:
                messages.success(request, _("Payment method '%s' is now active.") % method.title)
            else:
                messages.success(request, _("Payment method '%s' is now inactive.") % method.title)
        return redirect(reverse('dashboard:dashboard_payment:payment-method-list'))


class PaymentsOverviewView(PaymentsPermissionMixin, generic.TemplateView):
    template_name = 'oscar/dashboard/payment/overview.html'

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        period = parse_period(self.request.GET.get('period'))
        start = stats.period_start(period)
        ctx.update(period=period, periods=PERIODS, totals=stats.totals_by_currency(start),
                   by_method=stats.totals_by_method(start), recent=stats.recent_payments())
        return ctx


class PaymentListView(PaymentsPermissionMixin, generic.ListView):
    template_name = 'oscar/dashboard/payment/payments/payment_list.html'
    context_object_name = 'payments'
    paginate_by = 25

    def get_queryset(self):
        self.filter_form = PaymentFilterForm(self.request.GET or None)
        queryset = stats.payments_queryset()
        return self.filter_form.filter(queryset) if self.request.GET else queryset

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['filter_form'] = self.filter_form
        query = self.request.GET.copy()
        query.pop('page', None)
        ctx['query_string'] = query.urlencode()
        return ctx


class PaymentDetailView(PaymentsPermissionMixin, generic.DetailView):
    template_name = 'oscar/dashboard/payment/payments/payment_detail.html'
    context_object_name = 'payment'

    def get_queryset(self):
        return stats.payments_queryset()

    def get(self, request, *args, **kwargs):
        response = super().get(request, *args, **kwargs)  # 404 for unknown ids; permission is checked in dispatch
        audit_logger.info('payment_audit action=payment_view schema=%s user_id=%s source_id=%s', connection.schema_name,
                          request.user.pk, self.object.pk)
        return response

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['transactions'] = self.object.transactions.order_by('date_created')
        ctx['paypal'] = PaypalTransaction.objects.filter(number=self.object.order.number).order_by('-pk').first()
        return ctx

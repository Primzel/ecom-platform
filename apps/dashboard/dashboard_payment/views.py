from django.contrib import messages
from django.contrib.auth.mixins import PermissionRequiredMixin
from django.db import connection
from django.http import Http404
from django.shortcuts import redirect
from django.urls import reverse, reverse_lazy
from django.utils.translation import gettext_lazy as _
from django.views import View, generic
from oscar.core.loading import get_model

from apps.checkout.gateways import enabled_gateway_slugs
from apps.dashboard.dashboard_payment import services
from apps.dashboard.dashboard_payment.forms import PaymentMethodForm

PaymentMethod = get_model('payment', 'PaymentMethod')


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


class PaymentMethodCreateView(_PaymentMethodFormMixin, generic.CreateView):
    extra_context = {'title': _('Add a payment method')}


class PaymentMethodUpdateView(_PaymentMethodFormMixin, generic.UpdateView):
    extra_context = {'title': _('Edit payment method')}

    def get_queryset(self):
        return PaymentMethod.objects.select_related('payment_gateway')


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
        else:
            if active:
                messages.success(request, _("Payment method '%s' is now active.") % method.title)
            else:
                messages.success(request, _("Payment method '%s' is now inactive.") % method.title)
        return redirect(reverse('dashboard:dashboard_payment:payment-method-list'))

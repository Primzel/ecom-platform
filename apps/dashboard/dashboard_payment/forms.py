import re

from django import forms
from django.utils.translation import gettext_lazy as _
from oscar.core.loading import get_model

from apps.checkout.gateways import enabled_gateway_slugs
from apps.dashboard.settings.currency import currency_factor, store_currency

PaymentMethod = get_model('payment', 'PaymentMethod')
AvailablePaymentGateway = get_model('payment_gateways', 'AvailablePaymentGateway')
SourceType = get_model('payment', 'SourceType')

SECRET_FIELDS = ('secret_key', 'signing_secret_key')
CURRENCY_CODE = re.compile(r'^[A-Z]{3}$')
# A hint of the last four characters is shown only for values long enough that it gives little away.
HINT_MIN_LENGTH = 12

PERIODS = (7, 30, 90)
DEFAULT_PERIOD = 30


def parse_period(value):
    """Days for the overview period; anything not offered falls back to the default."""
    return int(value) if value in {str(days) for days in PERIODS} else DEFAULT_PERIOD


def allowed_gateways(tenant):
    """Active gateways the store's tier allows. Same rule as checkout."""
    return AvailablePaymentGateway.objects.filter(
        is_active=True, slug__in=enabled_gateway_slugs(tenant)).order_by('name')


def _secret_input():
    return forms.CharField(required=False, strip=True,
                           widget=forms.PasswordInput(render_value=False, attrs={'autocomplete': 'new-password'}))


class PaymentMethodForm(forms.ModelForm):
    secret_key = _secret_input()
    signing_secret_key = _secret_input()

    class Meta:
        model = PaymentMethod
        fields = ('title', 'payment_gateway', 'publishable_key', 'secret_key', 'signing_secret_key',
                  'price_currency', 'currency_factory', 'charges')

    def __init__(self, *args, tenant, **kwargs):
        super().__init__(*args, **kwargs)
        # The model default is callable, which makes Django compare against a hidden "initial-" input.
        # Compare against the stored value instead, so audit field names are accurate.
        self.fields['price_currency'].show_hidden_initial = False
        self.is_new = self.instance.pk is None
        # A basket has one currency, so every method charges in the store's. It changes from Store settings.
        currency = self.fields['price_currency']
        currency.disabled = True
        currency.help_text = _('Your store currency. Change it in Store settings.')
        if self.is_new:
            code = store_currency()
            self.instance.price_currency = code
            self.initial['price_currency'] = code
            self.initial['currency_factory'] = currency_factor(code)
        self.fields['secret_key'].label = _('Secret key')
        self.fields['signing_secret_key'].label = _('Signing secret key')
        gateway = self.fields['payment_gateway']
        if self.is_new:
            gateway.queryset = allowed_gateways(tenant)
            self.fields['secret_key'].required = True
        else:
            gateway.queryset = AvailablePaymentGateway.objects.filter(pk=self.instance.payment_gateway_id)
            gateway.disabled = True
            gateway.help_text = _('The gateway cannot be changed. Add a new payment method instead.')
            for name in SECRET_FIELDS:
                self.fields[name].help_text = self._secret_hint(getattr(self.instance, name))

    @staticmethod
    def _secret_hint(value):
        if not value:
            return _('Not set.')
        if len(value) >= HINT_MIN_LENGTH:
            return _('Set (ends in ••••%(last)s). Leave blank to keep it.') % {'last': value[-4:]}
        return _('Set. Leave blank to keep it.')

    def _clean_secret(self, name):
        value = self.cleaned_data.get(name, '')
        if value:
            return value
        if not self.is_new:
            return getattr(self.instance, name)
        return value if name == 'secret_key' else None

    def clean_secret_key(self):
        return self._clean_secret('secret_key')

    def clean_signing_secret_key(self):
        return self._clean_secret('signing_secret_key')

    def clean_price_currency(self):
        value = (self.cleaned_data.get('price_currency') or '').strip().upper()
        if not CURRENCY_CODE.match(value):
            raise forms.ValidationError(_('Enter a three-letter currency code, for example GBP.'))
        return value

    def clean_currency_factory(self):
        value = self.cleaned_data.get('currency_factory')
        if value is None or value < 1:
            raise forms.ValidationError(_('The currency factor must be 1 or more.'))
        return value

    def clean_charges(self):
        value = self.cleaned_data.get('charges')
        if value is None or value < 0:
            raise forms.ValidationError(_('Charges cannot be negative.'))
        return value

    def changed_field_names(self):
        """Names only, for the audit log. A secret counts as changed when a new value was typed."""
        names = [name for name in self.changed_data if name not in SECRET_FIELDS]
        names += [name for name in SECRET_FIELDS if self.data.get(self.add_prefix(name))]
        return sorted(set(names))


class PaymentFilterForm(forms.Form):
    date_from = forms.DateField(label=_('From'), required=False, widget=forms.DateInput(attrs={'type': 'date'}))
    date_to = forms.DateField(label=_('To'), required=False, widget=forms.DateInput(attrs={'type': 'date'}))
    method = forms.ModelChoiceField(label=_('Payment method'), required=False,
                                    queryset=SourceType.objects.order_by('name'))
    order_number = forms.CharField(label=_('Order number'), required=False, max_length=128)

    def filter(self, queryset):
        """Invalid filters show their errors and match nothing, rather than silently showing everything."""
        if not self.is_valid():
            return queryset.none()
        data = self.cleaned_data
        if data['date_from']:
            queryset = queryset.filter(order__date_placed__date__gte=data['date_from'])
        if data['date_to']:
            queryset = queryset.filter(order__date_placed__date__lte=data['date_to'])
        if data['method']:
            queryset = queryset.filter(source_type=data['method'])
        if data['order_number']:
            queryset = queryset.filter(order__number=data['order_number'].strip())
        return queryset

from django import forms

from apps.subscriptions import services
from apps.subscriptions.models import TenantEntitlementOverride, TenantSubscription, Tier, TierEntitlement

NOTE_HELP = 'Why this change was made (kept in the event history, never written to logs).'


def _note_field(**kwargs):
    kwargs.setdefault('help_text', NOTE_HELP)
    return forms.CharField(widget=forms.Textarea(attrs={'rows': 2}), **kwargs)


class SubscriptionForm(forms.ModelForm):
    note = _note_field()

    class Meta:
        model = TenantSubscription
        fields = ['tenant', 'tier', 'current_period_end', 'billing_cycle']


class TierForm(forms.ModelForm):
    note = _note_field()

    class Meta:
        model = Tier
        fields = ['name', 'slug', 'description', 'is_public', 'is_fallback', 'is_trial', 'grace_days',
                  'display_order']


VALUE_FIELDS = ('enabled', 'unlimited', 'limit')


class TierEntitlementForm(forms.ModelForm):
    class Meta:
        model = TierEntitlement
        fields = list(VALUE_FIELDS)

    def clean(self):
        data = super().clean()
        if self.instance.entitlement_id:
            services.validate_values(self.instance.entitlement, data.get('enabled', False), data.get('limit') or 0,
                                     data.get('unlimited', False))
        return data


class OverrideForm(forms.ModelForm):
    class Meta:
        model = TenantEntitlementOverride
        fields = ['tenant', 'entitlement', 'enabled', 'unlimited', 'limit', 'expires_at', 'note']
        help_texts = {'note': NOTE_HELP}

    def clean(self):
        data = super().clean()
        entitlement = data.get('entitlement') or (self.instance.entitlement if self.instance.pk else None)
        if entitlement is not None:
            services.validate_values(entitlement, data.get('enabled', False), data.get('limit') or 0,
                                     data.get('unlimited', False), data.get('expires_at'))
        return data


class ExtendGraceForm(forms.Form):
    until = forms.DateField(widget=forms.DateInput(attrs={'type': 'date'}))
    note = forms.CharField(widget=forms.Textarea(attrs={'rows': 3}), help_text=NOTE_HELP)


class ReasonForm(forms.Form):
    note = forms.CharField(widget=forms.Textarea(attrs={'rows': 3}), label='Reason / note', help_text=NOTE_HELP)

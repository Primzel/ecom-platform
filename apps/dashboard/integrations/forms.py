"""Collect input for the dashboard pages. Validation rules live in validators/services; forms only shape data."""
from django import forms
from django.utils.translation import gettext_lazy as _

from apps.dashboard.integrations.constants import (ANALYTICS, CONSENT_CATEGORIES, KIND_INLINE, KINDS,
                                                   PLACEMENT_BODY_END, PLACEMENTS)


class IntegrationForm(forms.Form):
    enabled = forms.BooleanField(required=False, label=_('Enabled'))
    version = forms.CharField(required=False, widget=forms.HiddenInput)

    def __init__(self, provider, *args, **kwargs):
        kwargs.setdefault('prefix', provider.key)
        super().__init__(*args, **kwargs)
        self.provider = provider
        for field in provider.fields:
            self.fields[field.name] = forms.CharField(label=field.label, required=False, max_length=64,
                                                      help_text=field.help_text)

    @staticmethod
    def initial_for(provider, row):
        if row is None:
            return {'enabled': False, 'version': ''}
        initial = {'enabled': row.enabled, 'version': row.version}
        initial.update(row.config)
        return initial

    def service_data(self):
        return {'enabled': self.cleaned_data['enabled'],
                'config': {field.name: self.cleaned_data[field.name].strip() for field in self.provider.fields}}


class CustomScriptForm(forms.Form):
    name = forms.CharField(label=_('Name'), max_length=100)
    placement = forms.ChoiceField(label=_('Where it loads'), choices=PLACEMENTS)
    kind = forms.ChoiceField(label=_('Type'), choices=KINDS, widget=forms.RadioSelect)
    code = forms.CharField(label=_('JavaScript'), required=False, strip=False,
                           widget=forms.Textarea(attrs={'rows': 12, 'spellcheck': 'false',
                                                        'class': 'text-monospace'}),
                           help_text=_('JavaScript only, without <script> tags. Up to 20 KB.'))
    src_url = forms.CharField(label=_('Script URL'), required=False, max_length=2048,
                              help_text=_('An https:// address on one of the allowed hosts, using only ASCII characters '
                                          '(xn-- form for international domain names).'))
    allowed_hosts = forms.CharField(label=_('Allowed hosts'), required=False,
                                    widget=forms.Textarea(attrs={'rows': 3}),
                                    help_text=_('One per line, such as cdn.example.com or *.example.com. The script '
                                                'may load from and send data to these hosts only. Enter international '
                                                'domain names in xn-- (punycode) form.'))
    consent_category = forms.ChoiceField(label=_('Cookie category'), choices=CONSENT_CATEGORIES)
    enabled = forms.BooleanField(label=_('Enabled'), required=False)
    acknowledge = forms.BooleanField(label=_('I understand this code runs in every shopper\'s browser on catalogue '
                                             'and basket pages, and that I am responsible for what it does.'),
                                     required=False)
    version = forms.CharField(required=False, widget=forms.HiddenInput)

    @staticmethod
    def initial_for(script):
        if script is None:
            return {'placement': PLACEMENT_BODY_END, 'kind': KIND_INLINE, 'consent_category': ANALYTICS,
                    'enabled': True, 'version': ''}
        return {'name': script.name, 'placement': script.placement, 'kind': script.kind, 'code': script.code,
                'src_url': script.src_url, 'allowed_hosts': '\n'.join(script.allowed_hosts),
                'consent_category': script.consent_category, 'enabled': script.enabled, 'version': script.version}

    def service_data(self):
        data = {name: self.cleaned_data[name] for name in
                ('name', 'placement', 'kind', 'code', 'src_url', 'consent_category', 'enabled')}
        data['allowed_hosts'] = [line.strip() for line in self.cleaned_data['allowed_hosts'].splitlines()
                                 if line.strip()]
        return data


class ConsentForm(forms.Form):
    banner_enabled = forms.BooleanField(label=_('Show the cookie banner'), required=False,
                                        help_text=_('Turn off only if you collect consent another way. While it is '
                                                    'off, every tag loads without asking shoppers.'))
    banner_text = forms.CharField(label=_('Banner text'), max_length=500, widget=forms.Textarea(attrs={'rows': 3}))
    privacy_url = forms.CharField(label=_('Privacy policy link'), required=False, max_length=2048)
    reprompt = forms.BooleanField(label=_('Ask every shopper again'), required=False,
                                  help_text=_('Use after adding a tool that needs new consent.'))
    version = forms.CharField(required=False, widget=forms.HiddenInput)

    @staticmethod
    def initial_for(consent):
        return {'banner_enabled': consent.banner_enabled, 'banner_text': consent.banner_text,
                'privacy_url': consent.privacy_url, 'version': consent.version if consent.pk else ''}

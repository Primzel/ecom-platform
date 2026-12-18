"""Validation for the store settings JSON payload. ModelForm also runs the model fields' validators."""
import re

from django import forms
from django.utils.translation import gettext_lazy as _

from apps.dashboard.settings.models import Setting

EDITABLE_FIELDS = ['store_name', 'tagline', 'logo_size', 'store_from_email', 'store_phone_number']
# The store name goes into email subjects and both go into page titles: one line of text only.
CONTROL_CHARS = re.compile(r'[\x00-\x1f\x7f]')


class SettingDataForm(forms.ModelForm):
    """Every editable field except the logo, which has its own endpoint, and is_active, which never changes here."""

    class Meta:
        model = Setting
        fields = EDITABLE_FIELDS

    def _one_line(self, name):
        value = self.cleaned_data.get(name)
        if value and CONTROL_CHARS.search(value):
            raise forms.ValidationError(_('Use a single line of text.'))
        return value

    def clean_store_name(self):
        return self._one_line('store_name')

    def clean_tagline(self):
        return self._one_line('tagline')

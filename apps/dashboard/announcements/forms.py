"""Validation for the announcement bar JSON payload. ModelForm also runs the models' validators and clean()."""
import re

from django import forms
from django.utils.translation import gettext_lazy as _

from apps.dashboard.announcements.models import AnnouncementBar, AnnouncementMessage

BAR_FIELDS = ['show_messages', 'autoplay', 'interval_seconds', 'style']
MESSAGE_FIELDS = ['text', 'link_type', 'link_category', 'link_product', 'link_page', 'link_url', 'is_visible',
                  'starts_at', 'ends_at']
# A message is one line in the top bar.
CONTROL_CHARS = re.compile(r'[\x00-\x1f\x7f]')


class AnnouncementBarForm(forms.ModelForm):
    class Meta:
        model = AnnouncementBar
        fields = BAR_FIELDS


class AnnouncementMessageForm(forms.ModelForm):
    """Every editable message field. The bar and the position are set by the service, never by the payload."""

    class Meta:
        model = AnnouncementMessage
        fields = MESSAGE_FIELDS

    def clean_text(self):
        value = self.cleaned_data.get('text')
        if value and CONTROL_CHARS.search(value):
            raise forms.ValidationError(_('Use a single line of text.'))
        return value

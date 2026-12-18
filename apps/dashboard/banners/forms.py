"""Validation for banner JSON payloads. ModelForm runs the model's clean() as well."""
import re

from django import forms
from django.utils.translation import gettext_lazy as _
from oscar.core.loading import get_model

Banner = get_model('banners', 'Banner')
BannerImage = get_model('banners', 'BannerImage')

# Single source for what counts as a colour: values end up in style attributes.
HEX_COLOR = re.compile(r'^#(?:[0-9A-Fa-f]{3}|[0-9A-Fa-f]{6}|[0-9A-Fa-f]{8})$')


class BannerForm(forms.ModelForm):
    class Meta:
        model = Banner
        fields = ['title']


class SlideDataForm(forms.ModelForm):
    """Every editable slide field except the images, which have their own endpoint, and the banner,
    which comes from the URL and can never be changed."""

    class Meta:
        model = BannerImage
        fields = ['heading', 'subheading', 'button_text', 'alt_text', 'link_type', 'link_category', 'link_product',
                  'link_page', 'link_url', 'color', 'text_color', 'is_visible', 'starts_at', 'ends_at']

    def _hex(self, name):
        value = self.cleaned_data.get(name)
        if value and not HEX_COLOR.match(value):
            raise forms.ValidationError(_('Enter a colour such as #FFFFFF.'))
        return value

    def clean_color(self):
        return self._hex('color')

    def clean_text_color(self):
        return self._hex('text_color')


class SlideForm(forms.ModelForm):
    """Legacy form used by the old dashboard views until they are replaced."""

    class Meta:
        model = BannerImage
        fields = '__all__'

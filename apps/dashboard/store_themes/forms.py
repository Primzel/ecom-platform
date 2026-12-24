from django import forms
from django.core.validators import FileExtensionValidator
from django.utils.translation import gettext_lazy as _


class UploadForm(forms.Form):
    """The `.zip` check is for the user's benefit only: the server trusts the zip magic bytes, never the name."""
    package = forms.FileField(
        label=_('Theme package (.zip)'),
        validators=[FileExtensionValidator(['zip'], message=_('Choose a .zip file.'))],
        widget=forms.FileInput(attrs={'accept': '.zip,application/zip'}),
    )

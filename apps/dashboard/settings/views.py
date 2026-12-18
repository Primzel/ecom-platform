"""Store settings dashboard page and its JSON endpoints. Staff only."""
from django.http import JsonResponse
from django.shortcuts import render
from django.utils.translation import gettext as _, gettext_lazy
from django.views import View

from apps.dashboard.ajax import JsonApiView, StaffRequiredMixin, api_response, error_response
from apps.dashboard.settings import services
from apps.dashboard.settings.models import Setting

TEMPLATE = 'settings/dashboard/store_settings.html'
LOGO_PRESETS = [
    ('small', gettext_lazy('Small'), '60x60'),
    ('medium', gettext_lazy('Medium'), '100x100'),
    ('large', gettext_lazy('Large'), '150x150'),
]


def page_strings():
    return {
        'saved': _('Settings saved'),
        'logoUploaded': _('Logo uploaded'),
        'logoRemoved': _('Logo removed'),
        'confirmRemoveLogo': _('Remove the logo? The storefront will show the store name instead of a logo.'),
        'badType': _('Use a JPEG, PNG or WebP image.'),
        'tooBig': _('Logos must be 2 MB or smaller.'),
        'saveFirst': _('Save the store name before adding a logo.'),
        'testSent': _('Test email sent to %(email)s'),
        'testUnsaved': _('Save your changes before sending a test email.'),
        'fixErrors': _('Please fix the highlighted fields.'),
        'forbidden': _('You are not allowed to change these settings.'),
        'failed': _('Something went wrong. Please try again.'),
        'loadFailed': _("Couldn't load the settings. Reload the page to try again."),
        'leave': _('You have unsaved changes.'),
        'storeNameEmpty': _('Your store name'),
        'fromLine': _('%(name)s <%(email)s>'),
        'fromDefault': _('The platform default address'),
    }


class StoreSettingsView(JsonApiView):
    """GET: the page. POST (JSON): save the settings; creates them when `version` is null."""
    http_method_names = ['get', 'post']

    def get(self, request):
        return render(request, TEMPLATE, {'presets': LOGO_PRESETS, 'strings': page_strings()})

    def handle(self, request, data):
        return services.serialize(services.save_settings(data, request.user))


class SettingsDataView(StaffRequiredMixin, View):
    http_method_names = ['get']

    def get(self, request):
        return JsonResponse(services.serialize(Setting.current()))


class LogoView(StaffRequiredMixin, View):
    """Multipart: `version`, and `file` to upload or `remove=1` to remove."""
    http_method_names = ['post']

    def post(self, request):
        image = request.FILES.get('file')
        if image is None and request.POST.get('remove') != '1':
            return error_response(_('Choose an image to upload.'), 400)
        version = request.POST.get('version') or None
        return api_response(lambda: services.serialize(services.set_logo(version, image, request.user)))


class TestEmailView(JsonApiView):
    """Sends the test email to the signed-in user's own address. The request body is ignored."""

    def post(self, request, *args, **kwargs):
        try:
            return super().post(request, *args, **kwargs)
        except services.RateLimited:
            return error_response(_('Please wait a minute before sending another test email.'), 429)

    def handle(self, request, data):
        return {'sent_to': services.send_test_email(request.user)}

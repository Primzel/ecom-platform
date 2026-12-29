"""Store settings dashboard page and its JSON endpoints. Staff only."""
from django.core.exceptions import PermissionDenied
from django.http import JsonResponse
from django.shortcuts import render
from django.utils.translation import gettext as _, gettext_lazy
from django.views import View
from oscar.core.loading import get_model

from apps.dashboard.ajax import JsonApiView, StaffRequiredMixin, api_response, error_response
from apps.dashboard.settings import footer, footer_services, mail_services, services
from apps.dashboard.settings.models import FooterSettings, Setting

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
        'mailSaved': _('Email server saved'),
        'mailForbidden': _('You are not allowed to change the email server.'),
        'mailUnsaved': _('You have unsaved email server changes.'),
    }


class StoreSettingsView(JsonApiView):
    """GET: the page. POST (JSON): save the settings; creates them when `version` is null."""
    http_method_names = ['get', 'post']

    def get(self, request):
        return render(request, TEMPLATE, {'presets': LOGO_PRESETS, 'strings': page_strings(),
                                          'can_manage_mail': mail_services.can_manage_mail(request.user),
                                          'security_choices': mail_services.StoreMailSettings.SECURITY_CHOICES})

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


class MailSettingsView(JsonApiView):
    """GET: the store's mail server, without the password. POST (JSON): save it. Superusers or staff with
    settings.change_mail_server only, checked here and again in mail_services."""
    http_method_names = ['get', 'post']

    def dispatch(self, request, *args, **kwargs):
        # StaffRequiredMixin (via JsonApiView) runs first and sends anonymous users to 403/login.
        if request.user.is_authenticated and not mail_services.can_manage_mail(request.user):
            raise PermissionDenied
        return super().dispatch(request, *args, **kwargs)

    def get(self, request):
        return api_response(lambda: mail_services.load_mail_settings(request.user))

    def handle(self, request, data):
        return mail_services.serialize_mail(mail_services.save_mail_settings(data, request.user))


FOOTER_TEMPLATE = 'settings/dashboard/footer_settings.html'
Menu = get_model('configurable_menu', 'PartnerConfigurableMenu')


def footer_strings():
    return {
        'saved': _('Footer saved'),
        'fixErrors': _('Please fix the highlighted fields.'),
        'forbidden': _('You are not allowed to change the footer.'),
        'failed': _('Something went wrong. Please try again.'),
        'loadFailed': _("Couldn't load the footer settings. Reload the page to try again."),
    }


class FooterSettingsView(JsonApiView):
    """GET: the page. POST (JSON): save the footer settings; creates them when `version` is null."""
    http_method_names = ['get', 'post']

    def get(self, request):
        return render(request, FOOTER_TEMPLATE, {
            'icons': footer.FEATURE_ICONS,
            'networks': footer.SOCIAL_NETWORKS,
            'max_features': footer.MAX_FEATURES,
            'title_max': footer.TITLE_MAX,
            'text_max': footer.TEXT_MAX,
            'url_max': footer.URL_MAX,
            'copyright_max': footer.COPYRIGHT_MAX,
            'footer_menu': Menu.objects.filter(is_footer=True).first(),
            'strings': footer_strings(),
            'config': {'icons': footer.FEATURE_ICONS, 'networks': footer.SOCIAL_KEYS,
                       'maxFeatures': footer.MAX_FEATURES},
        })

    def handle(self, request, data):
        return footer_services.serialize_footer(footer_services.save_footer(data, request.user))


class FooterDataView(StaffRequiredMixin, View):
    http_method_names = ['get']

    def get(self, request):
        return JsonResponse(footer_services.serialize_footer(FooterSettings.current()))

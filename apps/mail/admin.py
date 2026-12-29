"""Platform admin: the default mail server. Public schema, a PLATFORM_ADMIN_HOSTS host and an active superuser only
(apps.themes.admin.can_manage, deny by default). A store's own admin site never lists it.

The password is write-only: the form never renders it, a blank field keeps the saved one and "Remove saved
password" clears it. Port, TLS and host syntax are checked; private addresses are allowed here (a relay on the
operator's own network), unlike store servers. Audit lines name fields only.
"""
from django import forms
from django.contrib import admin, messages
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.core.mail import EmailMessage, get_connection
from django.db import transaction
from django.http import HttpResponseNotAllowed, HttpResponseRedirect
from django.urls import path, reverse
from django.utils.translation import gettext as _, gettext_lazy

from apps.mail.audit import audit
from apps.mail.guards import MailHostRefused, check_static, resolve_addresses
from apps.mail.messages import refusal_error
from apps.mail.models import PlatformMailSettings
from apps.themes.admin import can_manage

BACKEND = 'apps.mail.backends.TenantMailBackend'
FIELDS = ('enabled', 'host', 'port', 'security', 'username', 'default_from_email')
TEST_EMAIL_INTERVAL = 60  # seconds, per user


class PlatformMailForm(forms.ModelForm):
    password = forms.CharField(label=gettext_lazy('Password'), required=False, strip=False, max_length=1024,
                               widget=forms.PasswordInput(render_value=False, attrs={'autocomplete': 'new-password'}))
    clear_password = forms.BooleanField(label=gettext_lazy('Remove saved password'), required=False)

    class Meta:
        model = PlatformMailSettings
        fields = FIELDS  # not the password: it is applied in save_model, never rendered

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk and self.instance.password_set:
            self.fields['password'].help_text = _('A password is saved. Leave this empty to keep it.')
        else:
            del self.fields['clear_password']

    def clean_host(self):
        return (self.cleaned_data.get('host') or '').strip()

    def clean(self):
        cleaned = super().clean()
        if cleaned.get('enabled') and not self.errors:
            try:
                check_static(cleaned.get('host'), cleaned.get('port'), cleaned.get('security'))
                resolve_addresses(cleaned['host'], cleaned['port'], public_only=False)
            except MailHostRefused as refusal:
                field, message = refusal_error(refusal.reason)
                self.add_error(field, message)
        return cleaned


@admin.register(PlatformMailSettings)
class PlatformMailSettingsAdmin(admin.ModelAdmin):
    form = PlatformMailForm
    change_form_template = 'admin/mail/platformmailsettings/change_form.html'
    fieldsets = (
        (None, {'fields': ('enabled', 'host', 'port', 'security')}),
        (gettext_lazy('Sign-in'), {'fields': ('username', 'password', 'clear_password')}),
        (gettext_lazy('Sender'), {'fields': ('default_from_email',)}),
    )

    def get_fieldsets(self, request, obj=None):
        if obj is None or not obj.password_set:
            return tuple((name, {'fields': tuple(f for f in opts['fields'] if f != 'clear_password')})
                         for name, opts in self.fieldsets)
        return self.fieldsets

    def get_form(self, request, obj=None, change=False, **kwargs):
        # Only the model fields: the admin would otherwise add 'password' from the fieldsets, and the model form
        # would copy a blank password onto the row. The password is applied in save_model.
        kwargs['fields'] = FIELDS
        return super().get_form(request, obj, change, **kwargs)

    def has_module_permission(self, request):
        return can_manage(request)

    def has_view_permission(self, request, obj=None):
        return can_manage(request)

    def has_change_permission(self, request, obj=None):
        return can_manage(request)

    def has_add_permission(self, request, *args):
        return can_manage(request) and not PlatformMailSettings.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False

    def get_actions(self, request):
        return {}

    def changelist_view(self, request, extra_context=None):
        if not can_manage(request):
            raise PermissionDenied
        row = PlatformMailSettings.current()
        if row is None:
            return HttpResponseRedirect(reverse('admin:mail_platformmailsettings_add'))
        return HttpResponseRedirect(reverse('admin:mail_platformmailsettings_change', args=[row.pk]))

    def save_model(self, request, obj, form, change):
        # Checked again here, not only by the admin's permission hooks: only a platform superuser on the public
        # schema and a platform host ever writes this row.
        if not can_manage(request):
            raise PermissionDenied
        with transaction.atomic():
            changed = [name for name in FIELDS if name in form.changed_data]
            password, clear = form.cleaned_data.get('password'), form.cleaned_data.get('clear_password')
            cleared = bool(clear and obj.password_set)
            if cleared:
                obj.password = ''
            elif password:
                obj.password = password
                changed.append('password')
            if change:
                if not changed and not cleared:
                    return
                current = PlatformMailSettings.objects.select_for_update().get(pk=obj.pk)
                obj.version = current.version + 1
            else:
                obj.pk = PlatformMailSettings.SINGLETON_PK
            obj.save()
        if changed or not change:
            audit('saved', 'platform', request.user, changed)
        if cleared:
            audit('password_cleared', 'platform', request.user, ['password'])

    def get_urls(self):
        return [path('<int:object_id>/test-email/', self.admin_site.admin_view(self.test_email_view),
                     name='mail_platformmailsettings_test_email')] + super().get_urls()

    def test_email_view(self, request, object_id):
        """POST only. Sends one fixed message to the signed-in admin's own address through the saved settings."""
        if not can_manage(request):
            raise PermissionDenied
        if request.method != 'POST':
            return HttpResponseNotAllowed(['POST'])
        row = PlatformMailSettings.current()
        back = HttpResponseRedirect(reverse('admin:mail_platformmailsettings_change',
                                            args=[row.pk if row else object_id]))
        if row is None:
            messages.error(request, _('Save the mail server first.'))
            return back
        if not request.user.email:
            messages.error(request, _('Add an email address to your account first.'))
            return back
        if not cache.add('platform-mail:test-email:{}'.format(request.user.pk), True, TEST_EMAIL_INTERVAL):
            messages.error(request, _('Please wait a minute before sending another test email.'))
            return back
        message = EmailMessage(
            subject=_('Test email from the platform mail server'),
            body=_('This is a test email from the platform admin. If you can read it, the platform mail server '
                   'works.'),
            from_email=row.default_from_email or None, to=[request.user.email],
            connection=get_connection(BACKEND))
        try:
            message.send()
        except Exception as error:  # noqa: BLE001 - any failure; SMTP replies can hold addresses, so class only
            audit('test_failed', 'platform', request.user, result=type(error).__name__)
            messages.error(request, _("Couldn't send the test email (%(error)s).") % {'error': type(error).__name__})
            return back
        audit('test_sent', 'platform', request.user)
        messages.success(request, _('Test email sent to your account address.'))
        return back

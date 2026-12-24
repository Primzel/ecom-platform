"""Store dashboard: choose, preview, apply and roll back the storefront theme. Staff only (deny by default), and every
action is checked again in apps.themes.services. Dev only: serve theme assets from the local cache."""
from django.conf import settings
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.http import Http404
from django.shortcuts import redirect, render
from django.utils.translation import gettext as _
from django.views import View
from django.views.static import serve

from apps.dashboard.ajax import StaffRequiredMixin, optional_id
from apps.themes import services
from apps.themes.assets import clean_asset_path
from apps.themes.cache import get_cache
from apps.themes.errors import NotAllowed, PinConflict, ThemeError
from apps.themes.manifest import VERSION_RE, NAME_RE
from apps.themes.models import Theme, ThemeVersion
from apps.themes.resolver import active_theme

TEMPLATE = 'themes/dashboard/theme_chooser.html'


class ThemeChooserView(StaffRequiredMixin, View):
    http_method_names = ['get', 'post']

    def context(self, request):
        tenant = connection.tenant
        pin = services.current_pin(tenant)
        previewing = request.session.get(services.PREVIEW_SESSION_KEY)
        return {'versions': services.choosable_versions(tenant), 'pin': pin, 'previewing_id': previewing,
                'show_my_themes': self.show_my_themes(request, tenant)}

    @staticmethod
    def show_my_themes(request, tenant):
        """The "My themes" link: either custom-theme permission and the tier feature (the same check as the guards)."""
        from apps.dashboard.store_themes.constants import PERM_PUBLISH, PERM_UPLOAD
        from apps.themes.store_services import has_store_perm
        return has_store_perm(request.user, (PERM_UPLOAD, PERM_PUBLISH), tenant)

    def get(self, request):
        return render(request, TEMPLATE, self.context(request))

    def post(self, request):
        action = request.POST.get('action')
        try:
            if action == 'exit_preview':
                services.end_preview(request)
                return redirect('dashboard:themes:chooser')
            if action == 'rollback':
                services.rollback(user=request.user, lock_version=optional_id(request.POST.get('lock_version')))
                messages.success(request, _('The previous theme version is live again.'))
                return redirect('dashboard:themes:chooser')
            version = ThemeVersion.objects.select_related('theme').filter(
                pk=optional_id(request.POST.get('version_id'))).first()
            if version is None or action not in ('preview', 'apply'):
                raise NotAllowed(_('Choose a theme version.'))
            if action == 'preview':
                services.start_preview(request, version)
                return redirect('/')
            services.pin(version, user=request.user, lock_version=optional_id(request.POST.get('lock_version')))
            services.end_preview(request)
            messages.success(request, _('%(theme)s %(version)s is now live.') % {
                'theme': version.theme.display_name, 'version': version.version})
            return redirect('dashboard:themes:chooser')
        except PinConflict as error:
            return self.error(request, str(error), 409)
        except NotAllowed as error:
            return self.error(request, str(error), 403)
        except ThemeError:
            return self.error(request, _('That theme version is unavailable right now. Please try again later.'), 503)

    def error(self, request, message, status):
        context = self.context(request)
        context['error'] = message
        return render(request, TEMPLATE, context, status=status)


def dev_asset(request, name, version, path):
    """Dev and test only (THEME_SERVE_ASSETS): theme static files from the local cache. Production serves the asset
    target with nginx or a CDN instead. Only installed, non-revoked versions are served."""
    if not settings.THEME_SERVE_ASSETS or not NAME_RE.match(name) or not VERSION_RE.match(version):
        raise Http404
    try:
        clean_asset_path(path)
    except ValueError:
        raise Http404
    theme_version = ThemeVersion.objects.select_related('theme').filter(
        theme__name=name, version=version).exclude(status=ThemeVersion.STATUS_REVOKED).first()
    if theme_version is None:
        raise Http404
    if theme_version.theme.tier == Theme.TIER_STORE and not theme_version.is_approved:
        raise Http404  # like a real asset target: store-tier files are published only once approved
    try:
        folder = get_cache().ensure(theme_version)
    except ThemeError:
        raise Http404
    return serve(request, path, document_root=str(folder / 'static'))


# Responses of preview_asset: never cached or shared, never sniffed, and anything but a script or stylesheet is a
# sandboxed, unframeable document (SC-18). A CSP on a JS or CSS response does not affect <script src>/<link> use.
PREVIEW_ASSET_SAFE_TYPES = ('text/javascript', 'application/javascript', 'text/css')


def preview_asset(request, version_id, path):
    """A static file of an unreviewed store-tier version, for the two people who may see it before approval: the
    uploader previewing their own version (the resolver's JS binding) and the platform reviewer in the sandbox (the
    resolver's signed sandbox claim). Both are re-checked by the resolver on this very request; the version id must
    be the one it resolved. Anyone else gets a 404, as for an id that does not exist. SVG is never served."""
    allowed = (getattr(request, 'theme_preview_js_version_id', None) == version_id
               or (getattr(request, 'theme_review_sandbox', False) is True
                   and getattr(request, 'theme_sandbox_version_id', None) == version_id))
    theme_version = active_theme()  # the version the resolver chose for this request (or its fallback)
    if (not allowed or theme_version is None or theme_version.pk != version_id
            or theme_version.theme.tier != Theme.TIER_STORE or path.lower().endswith('.svg')):
        raise Http404
    try:
        clean_asset_path(path)
        folder = get_cache().ensure(theme_version)
    except (ValueError, ThemeError):
        raise Http404
    response = serve(request, path, document_root=str(folder / 'static'))
    response['X-Content-Type-Options'] = 'nosniff'
    response['Cache-Control'] = 'private, no-store'
    response['X-Frame-Options'] = 'DENY'
    content_type = response.get('Content-Type', '').split(';')[0].strip().lower()
    if content_type not in PREVIEW_ASSET_SAFE_TYPES:
        response['Content-Security-Policy'] = "sandbox; default-src 'none'"
        response.csp_sandboxed = True  # IntegrationsCSPMiddleware keeps this header (an uploaded file served as HTML)
    return response


def preview_context(request):
    """Context processor: tells storefront templates a staff preview is on, so they show the preview banner."""
    if not getattr(request, 'session', None) or not request.session.get(services.PREVIEW_SESSION_KEY):
        return {}
    version = active_theme()
    if version is None:
        return {}
    return {'theme_preview': {'name': version.theme.name, 'version': version.version}}

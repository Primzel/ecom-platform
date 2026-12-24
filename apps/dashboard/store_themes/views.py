"""Store dashboard: "My themes". Store staff upload theme packages, watch processing, submit versions for review,
preview them, make approved versions live and roll back (AC-3, AC-6).

Deny by default, two layers. Each view checks, in order: active staff (else 403), the custom-themes tier feature
(else the upsell page, via FeatureDisabled and TierMiddleware) and a custom-theme permission (else 403); each action
then needs its own permission. Every service in apps.themes.store_services / apps.themes.services checks all of it
again. Every id from the URL is looked up through `for_store(connection.tenant)` (directly or via
`store_services.get_store_version`), so another store's ids are 404.

Nothing here renders package file contents or template source: only names, versions, statuses, the reviewer's note
and lint findings (path, line, rule, message). The review report's diffs are for platform reviewers only.

Upload size: CsrfViewMiddleware would parse the multipart body before the view runs, so the upload view is
csrf_exempt at the outer layer, checks Content-Length first (before touching request.POST/FILES), installs a size-
capped upload handler and only then runs the real work under csrf_protect, so CSRF is still enforced. The web server
must cap the body as well (nginx client_max_body_size).
"""
from datetime import timedelta

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.core.files.uploadhandler import SkipFile, TemporaryFileUploadHandler
from django.core.paginator import Paginator
from django.db import connection
from django.http import Http404, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.template.defaultfilters import filesizeformat
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.utils.translation import gettext as _
from django.views import View
from django.views.decorators.csrf import csrf_exempt, csrf_protect

from apps.dashboard.ajax import StaffRequiredMixin, optional_id
from apps.dashboard.store_themes.constants import (FEATURE, LIMIT_THEMES_MAX, LIMIT_UPLOADS_PER_HOUR,
                                                   LIMIT_VERSIONS_KEPT, PERM_PUBLISH, PERM_UPLOAD)
from apps.dashboard.store_themes.forms import UploadForm
from apps.subscriptions.guards import FeatureDisabled, require_feature
from apps.subscriptions.middleware import upgrade_response
from apps.subscriptions.resolver import get_limit
from apps.themes import services, store_services
from apps.themes.errors import (LimitExceeded, NotAllowed, PackageInvalid, PinConflict, ThemeError,
                                UploadRejected)
from apps.themes.models import Theme, ThemeUploadJob
from apps.themes.resolver import PREVIEWABLE_STORE_STATUSES

PAGE_TEMPLATE = 'store_themes/my_themes.html'
DETAIL_TEMPLATE = 'store_themes/version_detail.html'
READ_PERMS = (PERM_UPLOAD, PERM_PUBLISH)
# Allow-list: anything else in the URL is 404. Preview takes either permission (as the preview service does).
ACTION_PERMS = {
    'preview': (PERM_UPLOAD, PERM_PUBLISH),
    'submit': (PERM_UPLOAD,),
    'make_live': (PERM_PUBLISH,),
    'rollback': (PERM_PUBLISH,),
}
ACTIONS = tuple(ACTION_PERMS)
PAGE_SIZE = 20
JOBS_SHOWN = 10
# Room for the multipart framing and the other form fields on top of the package itself.
BODY_OVERHEAD_BYTES = 1024 * 1024
ERROR_KEYS = ('path', 'line', 'rule', 'message')
# Errors the user can act on: the message is fixed, server-authored text (rendered autoescaped).
USER_ERRORS = (UploadRejected, LimitExceeded, PackageInvalid, NotAllowed)


def unavailable_message():
    return _('That theme version is unavailable right now. Please try again later.')


def wants_json(request):
    return ('application/json' in request.headers.get('Accept', '')
            or request.headers.get('X-Requested-With') == 'XMLHttpRequest')


def content_length_status(request, max_bytes):
    """The error status for the declared body size, or None. Reads the header only, never the body."""
    raw = request.META.get('CONTENT_LENGTH')
    if raw in (None, ''):
        return 411
    if not isinstance(raw, str) or not raw.isascii() or not raw.isdigit():
        return 400
    if int(raw) > max_bytes + BODY_OVERHEAD_BYTES:
        return 413
    return None


def too_large_message(max_bytes):
    return _('The package is larger than %(size)s.') % {'size': filesizeformat(max_bytes)}


class LimitedTemporaryFileUploadHandler(TemporaryFileUploadHandler):
    """Streams the upload to a temporary file (never to the quarantine) and drops any file over `max_bytes`."""

    def __init__(self, max_bytes, request=None):
        super().__init__(request)
        self.max_bytes = max_bytes
        self.exceeded = False
        self._received = 0

    def new_file(self, *args, **kwargs):
        self._received = 0
        super().new_file(*args, **kwargs)

    def receive_data_chunk(self, raw_data, start):
        self._received += len(raw_data)
        if self._received > self.max_bytes:
            self.exceeded = True
            raise SkipFile  # the parser closes (and so deletes) the partial temporary file
        return super().receive_data_chunk(raw_data, start)


def clean_errors(errors):
    """Only `{path, line, rule, message}` from stored job errors or lint findings: nothing else reaches a page."""
    if not isinstance(errors, list):
        return []
    return [{key: item.get(key) for key in ERROR_KEYS} for item in errors if isinstance(item, dict)]


class StoreThemesGate:
    """After StaffRequiredMixin in the MRO: the tier feature, then either custom-theme permission."""

    def dispatch(self, request, *args, **kwargs):
        try:
            require_feature(connection.tenant, FEATURE)
        except FeatureDisabled:
            if wants_json(request):
                return upgrade_response(request, FEATURE)  # 403 {"error": "feature_unavailable"}
            raise  # the upsell page, rendered by TierMiddleware.process_exception
        if not any(request.user.has_perm(perm) for perm in READ_PERMS):
            raise PermissionDenied
        return super().dispatch(request, *args, **kwargs)


def permission_flags(user):
    return {'can_upload': user.has_perm(PERM_UPLOAD), 'can_publish': user.has_perm(PERM_PUBLISH)}


def page_context(request, form=None, error=None):
    tenant = connection.tenant
    user = request.user
    page = Paginator(store_services.store_versions(user=user), PAGE_SIZE).get_page(request.GET.get('page'))
    jobs = list(store_services.store_jobs(user=user)[:JOBS_SHOWN])
    for job in jobs:
        job.clean_errors = clean_errors(job.errors)
    since = timezone.now() - timedelta(hours=1)
    try:
        max_bytes = store_services.max_upload_bytes(tenant)
    except UploadRejected:
        max_bytes = 0
    return {
        'page_obj': page,
        'versions': page.object_list,
        'jobs': jobs,
        'pending_statuses': (ThemeUploadJob.STATUS_QUEUED, ThemeUploadJob.STATUS_PROCESSING),
        'pin': services.current_pin(tenant),
        'form': form or UploadForm(),
        'error': error,
        'limits': {
            'themes': get_limit(tenant, LIMIT_THEMES_MAX),
            'versions_kept': get_limit(tenant, LIMIT_VERSIONS_KEPT),
            'uploads_per_hour': get_limit(tenant, LIMIT_UPLOADS_PER_HOUR),
            'max_bytes': max_bytes,
        },
        'usage': {
            'themes': Theme.objects.for_store(tenant).count(),
            'uploads_last_hour': ThemeUploadJob.objects.for_store(tenant).filter(created_at__gte=since).count(),
        },
        'previewable': PREVIEWABLE_STORE_STATUSES,
        **permission_flags(user),
    }


def error_response(request, message, status):
    """JSON with `status` for AJAX; otherwise a message and a redirect to the My themes page. Never re-render the page
    at another URL (an action URL): its upload form and links would then post to that view instead."""
    if wants_json(request):
        return JsonResponse({'error': str(message)}, status=status)
    messages.error(request, message)
    return redirect('dashboard:store_themes:my_themes')


def upload_error_response(request, message, status):
    """Upload errors. A 413 re-renders the page with that status: this view is the page URL, so the form still posts
    back here. Everything else is error_response."""
    if status == 413 and not wants_json(request):
        return render(request, PAGE_TEMPLATE, page_context(request, error=message), status=status)
    return error_response(request, message, status)


@method_decorator(csrf_exempt, name='dispatch')  # CSRF is enforced in post(), after the size checks; see the module doc
class MyThemesView(StaffRequiredMixin, StoreThemesGate, View):
    http_method_names = ['get', 'post']

    def get(self, request):
        return render(request, PAGE_TEMPLATE, page_context(request))

    def post(self, request):
        if not request.user.has_perm(PERM_UPLOAD):
            raise PermissionDenied
        try:
            max_bytes = store_services.max_upload_bytes(connection.tenant)
        except UploadRejected as error:
            return upload_error_response(request, str(error), 400)
        status = content_length_status(request, max_bytes)
        if status is not None:
            message = too_large_message(max_bytes) if status == 413 else _('The upload size is missing or invalid.')
            return upload_error_response(request, message, status)
        handler = LimitedTemporaryFileUploadHandler(max_bytes, request)
        request.upload_handlers = [handler]

        @csrf_protect
        def protected(request):
            return self.upload(request, handler, max_bytes)
        return protected(request)

    def upload(self, request, handler, max_bytes):
        request.FILES  # noqa: B018 (parse the body: the size-capped handler sets `exceeded`)
        if handler.exceeded:
            return upload_error_response(request, too_large_message(max_bytes), 413)
        form = UploadForm(request.POST, request.FILES)
        if not form.is_valid():
            if wants_json(request):
                return JsonResponse({'error': ' '.join(form.errors.get('package', [])) or _('Choose a .zip file.')},
                                    status=400)
            return render(request, PAGE_TEMPLATE, page_context(request, form=form), status=400)
        package = form.cleaned_data['package']
        try:
            job = store_services.start_upload(package, package.size, user=request.user)
        except USER_ERRORS as error:
            return upload_error_response(request, str(error), 400)
        except ThemeError:
            return upload_error_response(request, unavailable_message(), 503)
        if wants_json(request):
            return JsonResponse({'job_id': str(job.pk)}, status=202)
        messages.success(request, _('Your theme was uploaded. We are checking it now.'))
        return redirect('dashboard:store_themes:my_themes')


class JobStatusView(StaffRequiredMixin, StoreThemesGate, View):
    http_method_names = ['get']

    def get(self, request, job_id):
        job = store_services.store_jobs(user=request.user).filter(pk=job_id).first()
        if job is None:
            raise Http404
        return JsonResponse({'status': job.status, 'errors': clean_errors(job.errors)})


class VersionDetailView(StaffRequiredMixin, StoreThemesGate, View):
    http_method_names = ['get']

    def get(self, request, pk):
        version = store_services.get_store_version(pk, user=request.user)
        report = version.review_report if isinstance(version.review_report, dict) else {}
        return render(request, DETAIL_TEMPLATE, {
            'version': version,
            'pin': services.current_pin(connection.tenant),
            'lint': clean_errors(report.get('lint')),
            'previewable': PREVIEWABLE_STORE_STATUSES,
            **permission_flags(request.user),
        })


class VersionActionView(StaffRequiredMixin, StoreThemesGate, View):
    http_method_names = ['post']

    def post(self, request, pk, action):
        perms = ACTION_PERMS.get(action)
        if perms is None:
            raise Http404
        if not any(request.user.has_perm(perm) for perm in perms):
            raise PermissionDenied
        version = store_services.get_store_version(pk, user=request.user)  # another store's id: 404
        try:
            return getattr(self, action)(request, version)
        except PinConflict as error:
            return error_response(request, str(error), 409)
        except USER_ERRORS as error:
            return error_response(request, str(error), 400)
        except ThemeError:
            return error_response(request, unavailable_message(), 503)

    def done(self, request, message, to):
        if wants_json(request):
            return JsonResponse({'redirect': to})
        if message:
            messages.success(request, message)
        return redirect(to)

    def submit(self, request, version):
        version = store_services.submit(version, user=request.user)
        return self.done(request, _('%(theme)s %(version)s was sent for review.') % {
            'theme': version.theme.display_name, 'version': version.version},
            to=reverse('dashboard:store_themes:version_detail', args=[version.pk]))

    def preview(self, request, version):
        services.start_preview(request, version)
        return self.done(request, None, to='/')

    def make_live(self, request, version):
        services.pin(version, user=request.user, lock_version=optional_id(request.POST.get('lock_version')))
        services.end_preview(request)
        return self.done(request, _('%(theme)s %(version)s is now live.') % {
            'theme': version.theme.display_name, 'version': version.version},
            to=reverse('dashboard:store_themes:my_themes'))

    def rollback(self, request, version):
        pin = services.current_pin(connection.tenant)
        if pin is None or pin.version_id != version.pk:
            raise NotAllowed(_('Only the live version can be rolled back.'))
        services.rollback(user=request.user, lock_version=optional_id(request.POST.get('lock_version')))
        return self.done(request, _('The previous theme version is live again.'), to=reverse('dashboard:store_themes:my_themes'))

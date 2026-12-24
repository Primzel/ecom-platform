"""Store-uploaded themes: upload -> quarantine -> validate -> lint -> scan -> sign -> publish, store submit, and the
platform review (AC-3, AC-6, AU-12, SI-3, SI-10).

Authorisation is checked here as well as in the views (deny by default):
- store functions need, on a store schema only, an active staff user holding the permission and a tier with
  `themes.custom_themes`; the tenant always comes from `connection.tenant`, and every lookup goes through
  `for_store(tenant)`, so another store's ids are 404;
- platform functions (approve_store, reject, review_queue) need, on the public schema only, an active superuser or
  a staff user holding `themes.review_store_theme`.
Every call, allowed or denied, writes an audit event (ids, names, versions and schema only: never upload filenames or
file contents).

process_upload is the Celery task body and runs on the public schema. It never holds a row lock during the slow work:
1. claim: a short transaction locks the job, requires `queued` (or `processing`, a retry) and marks it `processing`;
2. prepare, with no lock and no writes: read the quarantined package, validate, lint, scan, rewrite the manifest,
   build, sign and compute the review report;
3. commit: one transaction locks the store's tenant row (serialising one store's uploads, so caps can't race) and
   the job, checks the job is still `processing` and belongs to the tenant, re-checks version order and caps,
   archives over-cap versions, writes the theme store, creates the rows and verifies the package through the cache.
   If anything after the store write fails, the written package is deleted again (best effort) before the error
   propagates. Assets are published only when the platform approves the version (approve_store, on commit).
Nothing is written to the theme store or the registry before the scan passes, so a retry after ScannerUnavailable
(the job stays `processing`) simply starts again from the quarantine file. A package already in the store for a
version with no ThemeVersion row is an orphan of an earlier failed attempt: identical bytes are reused, other bytes
are overwritten.

The review report diffs against the newest *approved* version of the theme (none: every file shows as added), so a
change can't be hidden in an unsubmitted version. submit() rebuilds it against the approved base of that moment.
"""
import dataclasses
import json
import logging
import shutil
import tempfile
import uuid
from datetime import timedelta
from functools import partial
from pathlib import Path

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, connection, transaction
from django.http import Http404
from django.utils import timezone
from django_tenants.utils import get_public_schema_name, schema_context

from apps.dashboard.store_themes.constants import (FEATURE, LIMIT_MAX_BYTES, LIMIT_THEMES_MAX,
                                                   LIMIT_UPLOADS_PER_HOUR, LIMIT_VERSIONS_KEPT, PERM_PUBLISH,
                                                   PERM_UPLOAD)
from apps.subscriptions.resolver import get_limit, has_feature
from apps.themes import services
from apps.themes.audit import audit
from apps.themes.cache import get_cache
from apps.themes.errors import (IncompatiblePlatform, LimitExceeded, ManifestInvalid, NotAllowed, PackageInvalid,
                                ScannerUnavailable, ScanTooLarge, SignatureInvalid, ThemeError, ThemeUnavailable,
                                UploadRejected, VersionExists)
from apps.themes.manifest import check_platform, semver_key
from apps.themes.models import (TenantThemeAllowance, TenantThemePin, Theme, ThemeUploadJob, ThemeVersion,
                                store_theme_name)
from apps.themes.package import build_package, digest, extract, read_package, sha256
from apps.themes.quarantine import get_quarantine, tenant_of
from apps.themes.review import build_report
from apps.themes.scan import ScanResult, scan_package
from apps.themes.signing import verify
from apps.themes.store import get_store
from apps.themes.store_signing import STORE_TIER, sign_store_package
from apps.themes.store_validate import validate_store_package
from apps.themes.validate import MANIFEST_NAME

logger = logging.getLogger(__name__)

REVIEW_PERM = 'themes.review_store_theme'
ZIP_MAGIC = b'PK\x03\x04'
ARCHIVABLE = (ThemeVersion.STATUS_INSTALLED, ThemeVersion.STATUS_REJECTED)
MAX_JOB_ERRORS = 200
MAX_NOTE_CHARS = 5000
INTERNAL_ERROR = 'The upload could not be processed. Try again, or contact support if it keeps failing.'
# Non-lint ThemeErrors become one job error with this rule (first match wins: subclasses before bases).
ERROR_RULES = (
    (ScanTooLarge, 'scan-too-large'),
    (LimitExceeded, 'limit-reached'),
    (VersionExists, 'version-exists'),
    (IncompatiblePlatform, 'incompatible-platform'),
    (ManifestInvalid, 'manifest-invalid'),
    (PackageInvalid, 'package-invalid'),
    (SignatureInvalid, 'signature-invalid'),
    (NotAllowed, 'not-allowed'),
    (ThemeUnavailable, 'unavailable'),
)


class _JobFailed(ThemeError):
    """Fails the job with these `{path, line, rule, message}` errors."""

    def __init__(self, errors):
        super().__init__('The upload failed.')
        self.errors = errors


def _error(rule, message, path=None, line=None):
    return {'path': path, 'line': line, 'rule': rule, 'message': message}


def _rule_for(error):
    return next((rule for kind, rule in ERROR_RULES if isinstance(error, kind)), 'upload-failed')


# --- authorisation ------------------------------------------------------------------------------------------

def _require_store_perm(user, perm, action, theme='-', version='-', target_id=None):
    """Store schema only; an active, authenticated staff user with `perm`; the tier has custom themes."""
    _require_any_store_perm(user, (perm,), action, theme=theme, version=version, target_id=target_id)


def _require_store_reader(user, action, target_id=None):
    """Read-only views of the store's own themes and jobs: either custom-theme permission will do."""
    _require_any_store_perm(user, (PERM_UPLOAD, PERM_PUBLISH), action, target_id=target_id)


def has_store_perm(user, perms, tenant):
    """The check behind the store guards, without auditing or raising: on a store schema, an active, authenticated
    staff user holding any of `perms`, and the tier has custom themes. Also used per request by the resolver."""
    return (not services._is_public() and tenant is not None and user is not None
            and getattr(user, 'is_authenticated', False) and getattr(user, 'is_active', False)
            and getattr(user, 'is_staff', False) and any(user.has_perm(perm) for perm in perms)
            and has_feature(tenant, FEATURE))


def _require_any_store_perm(user, perms, action, theme='-', version='-', target_id=None):
    allowed = has_store_perm(user, perms, getattr(connection, 'tenant', None))
    if not allowed:
        audit(action, theme=theme, version=version, user=user, result='denied', target_id=target_id)
        raise PermissionDenied


def _require_platform_reviewer(user, action, theme='-', version='-', target_id=None):
    """Public schema only; an active superuser, or active staff holding themes.review_store_theme."""
    allowed = (services._is_public() and user is not None and getattr(user, 'is_authenticated', False)
               and getattr(user, 'is_active', False)
               and (getattr(user, 'is_superuser', False)
                    or (getattr(user, 'is_staff', False) and user.has_perm(REVIEW_PERM))))
    if not allowed:
        audit(action, theme=theme, version=version, user=user, result='denied', target_id=target_id)
        raise PermissionDenied


def _pk_of(value):
    """A ThemeVersion's pk, or a positive integer id; None for anything else (which then 404s)."""
    if isinstance(value, ThemeVersion):
        return value.pk
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) < 19:
        return int(value) or None
    return None


# --- store side: upload --------------------------------------------------------------------------------------

def max_upload_bytes(tenant):
    """The plan's size limit, never above what the scanner accepts. Unlimited means the scanner's limit; 0 refuses."""
    limit = get_limit(tenant, LIMIT_MAX_BYTES)
    scanner = settings.THEME_CLAMD_STREAM_MAX_BYTES
    if limit is None:
        return scanner
    if limit <= 0:
        raise UploadRejected('Theme uploads are not part of this store\'s plan.')
    return min(limit, scanner)


def _size_text(size):
    return f'{size // (1024 * 1024)} MB' if size >= 1024 * 1024 else f'{size} bytes'


def _check_rate(tenant):
    limit = get_limit(tenant, LIMIT_UPLOADS_PER_HOUR)
    if limit is None:
        return
    since = timezone.now() - timedelta(hours=1)
    if limit <= 0 or ThemeUploadJob.objects.for_store(tenant).filter(created_at__gte=since).count() >= limit:
        raise LimitExceeded(f'This store may upload at most {max(limit, 0)} theme(s) an hour. Try again later.')


def _check_magic(fileobj):
    try:
        head = fileobj.read(len(ZIP_MAGIC))
        fileobj.seek(0)
    except (AttributeError, OSError, ValueError):
        raise UploadRejected('The upload could not be read.') from None
    if head != ZIP_MAGIC:
        raise UploadRejected('The file is not a zip archive with files in it.')


def _enqueue(job_pk):
    from apps.themes import tasks
    tasks.process_store_upload.delay(str(job_pk))


def start_upload(fileobj, size, *, user):
    """Cheap request-time checks, then stream the file to quarantine and queue a job. Returns the `queued` job.
    `size` is the client's declared size (untrusted): it is checked first and the stream is capped as well."""
    _require_store_perm(user, PERM_UPLOAD, 'upload')
    tenant = connection.tenant
    try:
        max_bytes = max_upload_bytes(tenant)
        if not isinstance(size, int) or isinstance(size, bool) or size < 0 or size > max_bytes:
            raise UploadRejected(f'The package is larger than {_size_text(max_bytes)}.')
        _check_rate(tenant)
        _check_magic(fileobj)
        try:
            key = get_quarantine().put(tenant.pk, fileobj, max_bytes)
        except PackageInvalid as error:  # over the streamed size cap
            raise UploadRejected(str(error)) from None
    except (UploadRejected, LimitExceeded):
        audit('upload', user=user, result='rejected')
        raise
    except ThemeError:
        audit('upload', user=user, result='error')
        raise

    from multitenancy.models import Tenant
    try:
        with transaction.atomic():
            # The tenant row lock serialises this store's uploads, so two at once can't both slip under the rate.
            Tenant.objects.select_for_update().get(pk=tenant.pk)
            _check_rate(tenant)
            job = ThemeUploadJob.objects.create(tenant_id=tenant.pk, uploaded_by_id=user.pk, quarantine_key=key)
            transaction.on_commit(partial(_enqueue, job.pk))
    except BaseException as error:
        _delete_quarantined(key, None)
        if isinstance(error, LimitExceeded):
            audit('upload', user=user, result='rejected')
        raise
    audit('upload', user=user, target_id=job.pk)
    return job


# --- the task body ---------------------------------------------------------------------------------------------

@dataclasses.dataclass
class _Prepared:
    name: str
    display_name: str
    version: str
    manifest: dict
    package: bytes
    signature: bytes
    key_id: str
    report: dict


def process_upload(job_id):
    """Validate, lint, scan, sign and publish one quarantined upload. Re-raises ScannerUnavailable (the job stays
    `processing`) so Celery retries; every other ThemeError fails the job with `{path, line, rule, message}`."""
    with schema_context(get_public_schema_name()):
        job = _claim(job_id)
        if job is None:
            return
        tenant = job.tenant
        try:
            prepared = _prepare(job, tenant)
            done = _commit(job.pk, tenant, prepared)
        except ScannerUnavailable:
            raise
        except _JobFailed as failed:
            _fail(job, tenant, failed.errors)
        except ThemeError as error:
            _fail(job, tenant, [_error(_rule_for(error), str(error), path=getattr(error, 'path', None))])
        except Exception as error:
            # No traceback at ERROR: exception text may quote uploaded content. The type and job id are enough to
            # find it; the traceback is available at DEBUG only.
            logger.error('Store theme upload job %s failed unexpectedly (%s).', job.pk, type(error).__name__)
            logger.debug('Store theme upload job %s traceback.', job.pk, exc_info=True)
            _fail(job, tenant, [_error('internal-error', INTERNAL_ERROR)])
        else:
            if done:
                _delete_quarantined(job.quarantine_key, job.pk)


def _claim(job_id):
    try:
        pk = uuid.UUID(str(job_id))
    except ValueError:
        logger.warning('Ignoring a store theme upload task with a malformed job id.')
        return None
    with transaction.atomic():
        job = (ThemeUploadJob.objects.select_for_update(of=('self',)).select_related('tenant')
               .filter(pk=pk).first())
        if job is None or job.status not in (ThemeUploadJob.STATUS_QUEUED, ThemeUploadJob.STATUS_PROCESSING):
            return None
        if job.status == ThemeUploadJob.STATUS_QUEUED:
            job.status = ThemeUploadJob.STATUS_PROCESSING
            job.save(update_fields=['status'])
    return job


def _check_job_tenant(job, tenant):
    try:
        owner = tenant_of(job.quarantine_key)
    except PackageInvalid:
        owner = None
    if owner is None or owner != job.tenant_id or job.tenant_id != tenant.pk:
        raise _JobFailed([_error('quarantine-tenant', 'This upload does not belong to this store.')])


def _prepare(job, tenant):
    """Everything slow, with no locks held and nothing written."""
    if not has_feature(tenant, FEATURE):
        raise NotAllowed('Custom themes are not part of this store\'s plan.')
    _check_job_tenant(job, tenant)
    data = get_quarantine().get(job.quarantine_key)
    manifest, archive = read_package(data)  # runs validate_entries and the template-load checks first
    files = {info.filename: archive.read(info) for info in archive.infolist()
             if not info.is_dir() and info.filename != MANIFEST_NAME}
    lint = validate_store_package(manifest, files)
    if lint:
        raise _JobFailed([item.as_dict() for item in lint])
    check_platform(manifest)
    scan = _scan(data, {MANIFEST_NAME: archive.read(MANIFEST_NAME), **files}, job, tenant)

    name = store_theme_name(tenant, manifest.name)
    store_manifest = dataclasses.replace(manifest, name=name, tier=Theme.TIER_STORE)
    package = _build(store_manifest, archive)
    signature = sign_store_package(package)
    key_id = verify(signature, digest(package), expected_tier=STORE_TIER)

    theme = Theme.objects.for_store(tenant).filter(name=name).first()
    report = _report(tenant, theme, files, scan)
    return _Prepared(name=name, display_name=manifest.display_name, version=manifest.version,
                     manifest=store_manifest.as_dict(), package=package, signature=signature, key_id=key_id,
                     report=report)


def _scan(data, entries, job, tenant):
    try:
        result = scan_package(data, entries)
    except (ScannerUnavailable, ScanTooLarge):
        audit('scan', result='error', schema=tenant.schema_name, target_id=job.pk)
        raise
    if not result.clean:
        audit('scan', result='infected', schema=tenant.schema_name, target_id=job.pk)
        raise _JobFailed([_error('malware', f'Rejected by the security scan ({result.signature}).')])
    audit('scan', result='clean', schema=tenant.schema_name, target_id=job.pk)
    return result


def _build(store_manifest, archive):
    """Unpack the validated upload (safe_join for every path), write the server's theme.json and rebuild it into a
    reproducible package."""
    folder = Path(tempfile.mkdtemp(prefix='store-theme-'))
    try:
        source = folder / 'theme'
        extract(archive, source)
        (source / MANIFEST_NAME).write_text(json.dumps(store_manifest.as_dict()))
        built, package = build_package(source)
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    if (built.name, built.version, built.tier) != (store_manifest.name, store_manifest.version, Theme.TIER_STORE):
        raise ManifestInvalid('The rebuilt package does not match the uploaded theme.json.')
    return package


def _newest(versions):
    return max(versions, key=lambda v: semver_key(v.version), default=None)


def _files_of(theme_version):
    """{path: bytes} of a registered version's templates/ and static/, read through the verifying cache."""
    folder = get_cache().ensure(theme_version)
    files = {}
    for top in ('templates', 'static'):
        for path in sorted((folder / top).rglob('*')):
            if path.is_file() and not path.is_symlink():
                files[path.relative_to(folder).as_posix()] = path.read_bytes()
    return files


def _approved_base(tenant, theme):
    """(version string, {path: bytes}) of the newest approved version of the theme, the review diff's base; (None,
    None) when nothing is approved yet. Raises ThemeUnavailable if the base can't be fetched: a report must never
    silently diff against the wrong base."""
    if theme is None:
        return None, None
    base = _newest(list(ThemeVersion.objects.for_store(tenant).filter(
        theme=theme, status=ThemeVersion.STATUS_APPROVED).select_related('theme')))
    if base is None:
        return None, None
    return base.version, _files_of(base)


def _report(tenant, theme, files, scan):
    base_version, base_files = _approved_base(tenant, theme)
    report = build_report(files, base_files, [], scan)
    report['previous_version'] = base_version
    return report


def _commit(job_pk, tenant, prepared):
    """All writes, in one transaction. Returns False if another worker already finished the job."""
    from multitenancy.models import Tenant
    events = []
    with transaction.atomic():
        Tenant.objects.select_for_update().get(pk=tenant.pk)
        job = ThemeUploadJob.objects.select_for_update().filter(pk=job_pk).first()
        if job is None:
            logger.warning('Store theme upload job %s disappeared before it could be committed.', job_pk)
            return False
        if job.status != ThemeUploadJob.STATUS_PROCESSING:
            return False
        _check_job_tenant(job, tenant)
        if not has_feature(tenant, FEATURE):
            raise NotAllowed('Custom themes are not part of this store\'s plan.')

        theme = Theme.objects.for_store(tenant).select_for_update().filter(name=prepared.name).first()
        if theme is None:
            limit = get_limit(tenant, LIMIT_THEMES_MAX)
            if limit is not None and Theme.objects.for_store(tenant).count() >= limit:
                raise LimitExceeded(f'This store may keep at most {limit} custom theme(s).')
            try:
                with transaction.atomic():
                    theme = Theme.objects.create(name=prepared.name, display_name=prepared.display_name,
                                                 tier=Theme.TIER_STORE, owner_tenant=tenant)
            except IntegrityError:
                raise _JobFailed([_error('name-taken', 'This theme name is already in use. Rename the theme.')])
        elif theme.display_name != prepared.display_name:
            theme.display_name = prepared.display_name
            theme.save(update_fields=['display_name'])

        existing = list(ThemeVersion.objects.for_store(tenant).filter(theme=theme).select_related('theme'))
        if any(semver_key(v.version) >= semver_key(prepared.version) for v in existing):
            newest = _newest(existing)
            raise _JobFailed([_error('version-not-newer', f'Version {prepared.version} must be higher than every '
                                                          f'existing version (the highest is {newest.version}).')])
        events += _make_room(tenant, theme, existing)
        _put(prepared)
        try:
            theme_version = ThemeVersion.objects.create(
                theme=theme, version=prepared.version, manifest=prepared.manifest,
                sha256=sha256(prepared.package), key_id=prepared.key_id, status=ThemeVersion.STATUS_INSTALLED,
                uploaded_by_id=job.uploaded_by_id, review_report=prepared.report)
            # Verifies signature and checksum through the cache. Assets are NOT published here: an unreviewed store
            # version's files are served only to its uploader and the reviewer (views.preview_asset) until
            # approve_store publishes them.
            get_cache().ensure(theme_version)
            job.status = ThemeUploadJob.STATUS_SUCCEEDED
            job.theme = theme
            job.errors = []
            job.finished_at = timezone.now()
            job.save(update_fields=['status', 'theme', 'errors', 'finished_at'])
        except BaseException:
            _remove_orphan(prepared, job_pk)  # the rows roll back; don't leave a signed package behind
            raise
    # Audited only once the transaction has gone through, so the log never shows a rolled-back change.
    for archived in events:
        audit('archive', theme=theme.name, version=archived, schema=tenant.schema_name)
    audit('process', theme=theme.name, version=prepared.version, schema=tenant.schema_name, target_id=job_pk)
    return True


def _make_room(tenant, theme, existing):
    """Archive the oldest unpinned installed/rejected versions so one more fits under custom_theme_versions_kept.
    Returns the archived version strings."""
    limit = get_limit(tenant, LIMIT_VERSIONS_KEPT)
    if limit is None:
        return []
    live = [v for v in existing if v.status != ThemeVersion.STATUS_ARCHIVED]
    excess = len(live) + 1 - limit
    if excess <= 0:
        return []
    pinned = set()
    for version_id, previous_id in TenantThemePin.objects.filter(tenant=tenant).values_list(
            'version_id', 'previous_version_id'):
        pinned.update((version_id, previous_id))
    candidates = sorted((v for v in live if v.status in ARCHIVABLE and v.pk not in pinned),
                        key=lambda v: (v.installed_at, v.pk))
    if len(candidates) < excess:
        raise LimitExceeded(f'This theme may keep at most {limit} version(s), and none can be archived to make '
                            f'room (submitted, approved and live versions are kept).')
    archived = []
    for version in candidates[:excess]:
        version.status = ThemeVersion.STATUS_ARCHIVED
        version.save(update_fields=['status'])
        archived.append(version.version)
    return archived


def _put(prepared):
    """Publish the signed package. Called only once version order has been checked under the lock, so no
    ThemeVersion row exists for this version. Something already in the store under the name is reused or replaced
    only if it verifies as a store-tier package (an orphan of a failed upload). Anything else, such as a platform
    package published but not yet installed, is never touched: the job fails `name-taken`."""
    store = get_store()
    if store.exists(prepared.name, prepared.version):
        stored, stored_signature = store.get(prepared.name, prepared.version)
        try:
            verify(stored_signature, digest(stored), expected_tier=STORE_TIER)
        except Exception:
            raise _JobFailed([_error('name-taken', 'This theme name and version are already in use. '
                                                   'Rename the theme or upload a higher version.')]) from None
        if sha256(stored) == sha256(prepared.package):
            return  # identical bytes (deterministic build and signature): reuse
        store.delete(prepared.name, prepared.version)
    store.put(prepared.name, prepared.version, prepared.package, prepared.signature)


def _remove_orphan(prepared, job_pk):
    try:
        get_store().delete(prepared.name, prepared.version)
    except Exception:
        logger.warning('Could not remove the theme store package left by store theme upload job %s.', job_pk)


def _fail(job, tenant, errors):
    if len(errors) > MAX_JOB_ERRORS:
        errors = errors[:MAX_JOB_ERRORS] + [_error('too-many-errors', f'Only the first {MAX_JOB_ERRORS} problems '
                                                                      f'are listed.')]
    with transaction.atomic():
        locked = ThemeUploadJob.objects.select_for_update().filter(pk=job.pk).first()
        if locked is None:
            logger.warning('Store theme upload job %s disappeared before it could be marked failed.', job.pk)
            return
        if locked.status not in (ThemeUploadJob.STATUS_QUEUED, ThemeUploadJob.STATUS_PROCESSING):
            return
        locked.status = ThemeUploadJob.STATUS_FAILED
        locked.errors = errors
        locked.finished_at = timezone.now()
        locked.save(update_fields=['status', 'errors', 'finished_at'])
    # Rules are short codes from this module and store_validate, never uploaded content.
    audit('process', result=f'failed:{errors[0]["rule"]}', schema=tenant.schema_name, target_id=job.pk)


def _delete_quarantined(key, job_pk):
    """Best effort: the daily cleanup removes anything left behind. Failed uploads stay (24 h) for support."""
    try:
        get_quarantine().delete(key)
    except Exception:
        logger.warning('Could not delete the quarantined package of store theme upload job %s.', job_pk)


# --- store side: listings and submit ---------------------------------------------------------------------------

def store_versions(*, user):
    """The current store's versions, newest first. Successful listings are not audited (log noise)."""
    _require_store_reader(user, 'list')
    return ThemeVersion.objects.for_store(connection.tenant).select_related('theme').order_by('-installed_at', '-pk')


def store_jobs(*, user):
    _require_store_reader(user, 'list')
    return ThemeUploadJob.objects.for_store(connection.tenant).select_related('theme').order_by('-created_at')


def get_store_version(pk, *, user):
    """One of the current store's own versions. Another store's id, or no such id, is 404 (audited denied)."""
    version_id = _pk_of(pk)
    target = version_id or 'invalid'
    _require_store_reader(user, 'view', target_id=target)
    version = None
    if version_id is not None:
        version = (ThemeVersion.objects.for_store(connection.tenant).select_related('theme')
                   .filter(pk=version_id).first())
    if version is None:
        audit('view', user=user, result='denied', target_id=target)
        raise Http404
    audit('view', theme=version.theme.name, version=version.version, user=user, target_id=version_id)
    return version


def submit(version, *, user):
    """Send an `installed` version to the platform review."""
    version_id = _pk_of(version)
    _require_store_perm(user, PERM_UPLOAD, 'submit', target_id=version_id or 'invalid')
    tenant = connection.tenant
    with transaction.atomic():
        locked = None
        if version_id is not None:
            locked = (ThemeVersion.objects.for_store(tenant).select_for_update(of=('self',))
                      .select_related('theme').filter(pk=version_id).first())
        if locked is None:
            audit('submit', user=user, result='denied', target_id=version_id or 'invalid')
            raise Http404
        name, number = locked.theme.name, locked.version
        if locked.status != ThemeVersion.STATUS_INSTALLED:
            audit('submit', theme=name, version=number, user=user, result='denied', target_id=version_id)
            raise NotAllowed('Only a version that is installed and not yet submitted can be sent for review.')
        try:
            locked.review_report = _rebased_report(tenant, locked)
        except ThemeError:
            audit('submit', theme=name, version=number, user=user, result='error', target_id=version_id)
            raise
        locked.status = ThemeVersion.STATUS_SUBMITTED
        locked.submitted_at = timezone.now()
        locked.save(update_fields=['status', 'submitted_at', 'review_report'])
    audit('submit', theme=name, version=number, user=user, target_id=version_id)
    return locked


def _rebased_report(tenant, theme_version):
    """The version's report rebuilt against the newest approved version now (another may have been approved since
    the upload). Files come from the verifying cache; the scan verdict is the one recorded at upload."""
    scan = theme_version.review_report.get('scan') or {}
    if scan.get('clean') is not True:
        raise NotAllowed('This version has no clean scan result.')
    return _report(tenant, theme_version.theme, _files_of(theme_version), ScanResult(clean=True, signature=None))


# --- platform side: review ---------------------------------------------------------------------------------------

def review_queue(*, user):
    """Submitted store versions, oldest first."""
    _require_platform_reviewer(user, 'review_queue')
    audit('review_queue', user=user)
    return (ThemeVersion.objects.filter(status=ThemeVersion.STATUS_SUBMITTED, theme__tier=Theme.TIER_STORE)
            .select_related('theme', 'theme__owner_tenant').order_by('submitted_at', 'pk'))


def _locked_submitted(version_id, action, user):
    locked = None
    if version_id is not None:
        locked = (ThemeVersion.objects.select_for_update(of=('self',)).select_related('theme', 'theme__owner_tenant')
                  .filter(pk=version_id, theme__tier=Theme.TIER_STORE).first())
    if locked is None or locked.status != ThemeVersion.STATUS_SUBMITTED:
        audit(action, theme=getattr(getattr(locked, 'theme', None), 'name', '-'),
              version=getattr(locked, 'version', '-'), user=user, result='denied', target_id=version_id or 'invalid')
        raise NotAllowed('Only a submitted store theme version can be reviewed.')
    return locked


def _publish_approved(version_id, user_id=None):
    """On commit of an approval: warm the cache and publish the version's assets (first time they are public). A
    failure is logged and audited; pin() publishes again (idempotent) before the version can go live."""
    version = ThemeVersion.objects.select_related('theme').filter(pk=version_id).first()
    if version is None or not version.is_approved:
        return
    try:
        services.publish_assets(version)
    except ThemeError as error:
        logger.warning('Could not publish the assets of approved store theme version %s (%s).', version_id,
                       type(error).__name__)
        audit('publish_assets', theme=version.theme.name, version=version.version, result='error',
              reason=type(error).__name__, target_id=version_id)
        return
    audit('publish_assets', theme=version.theme.name, version=version.version, target_id=version_id)


def approve_store(version, *, user):
    """submitted -> approved, and in the same transaction the allowance for the owning store (and only it)."""
    version_id = _pk_of(version)
    _require_platform_reviewer(user, 'approve', target_id=version_id or 'invalid')
    with transaction.atomic():
        locked = _locked_submitted(version_id, 'approve', user)
        theme, owner = locked.theme, locked.theme.owner_tenant
        if owner is None or not has_feature(owner, FEATURE):
            audit('approve', theme=theme.name, version=locked.version, user=user, result='denied',
                  schema=getattr(owner, 'schema_name', None), target_id=version_id)
            raise NotAllowed('The owning store no longer has custom themes, so the version cannot be approved.')
        now = timezone.now()
        locked.status = ThemeVersion.STATUS_APPROVED
        locked.approved_at = locked.reviewed_at = now
        locked.reviewed_by_id = user.pk
        locked.save(update_fields=['status', 'approved_at', 'reviewed_at', 'reviewed_by_id'])
        # Defence in depth: the allowance goes to the owner by construction, but the shared guard stays the one rule.
        services._require_store_owner(owner, theme, 'approve', user)
        TenantThemeAllowance.objects.get_or_create(tenant=owner, theme=theme)
        transaction.on_commit(partial(_publish_approved, locked.pk))  # assets go public only now
    audit('approve', theme=theme.name, version=locked.version, user=user, schema=owner.schema_name,
          target_id=version_id)
    return locked


def reject(version, note, *, user):
    """submitted -> rejected, with a note for the store (required)."""
    version_id = _pk_of(version)
    _require_platform_reviewer(user, 'reject', target_id=version_id or 'invalid')
    note = note.strip() if isinstance(note, str) else ''
    if not note or len(note) > MAX_NOTE_CHARS:
        audit('reject', user=user, result='invalid', target_id=version_id or 'invalid')
        raise NotAllowed(f'A note of 1 to {MAX_NOTE_CHARS} characters is required to reject a version.')
    with transaction.atomic():
        locked = _locked_submitted(version_id, 'reject', user)
        locked.status = ThemeVersion.STATUS_REJECTED
        locked.reviewed_at = timezone.now()
        locked.reviewed_by_id = user.pk
        locked.review_note = note
        locked.save(update_fields=['status', 'reviewed_at', 'reviewed_by_id', 'review_note'])
    audit('reject', theme=locked.theme.name, version=locked.version, user=user,
          schema=locked.theme.owner_tenant.schema_name, target_id=version_id)
    try:
        # Nothing is published before approval; this removes anything an earlier deployment published at upload.
        services.unpublish_assets(locked, user=user, reason='rejected')
    except ThemeError:
        logger.warning('Could not remove the assets of rejected store theme version %s.', version_id)
    return locked

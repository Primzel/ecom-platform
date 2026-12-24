"""Celery tasks for store-uploaded themes. All of them run on the low-priority `themes_uploads` queue (CELERY_TASK_ROUTES
and an explicit `queue=` on each task: the process task keeps its historic name `themes.process_store_upload`, which a
name-glob route would not match). The upload task only carries the job id; process_upload switches to the public
schema itself and re-checks everything from the job row.

Retries are done by hand, not with `autoretry_for`: after the last retry the job must be marked failed, and with
autoretry_for there is no hook between "retries exhausted" and the exception reaching the worker.

Daily jobs (CELERY_BEAT_SCHEDULE in settings/themes.py): cleanup_quarantine and enforce_custom_theme_entitlements.
Logs and return values carry counts only: quarantine keys contain tenant ids and are never logged at INFO.
"""
import logging
import random

from datetime import timedelta

from celery import shared_task
from django.db import InterfaceError, OperationalError
from django.utils import timezone
from django_tenants.utils import get_public_schema_name, schema_context

from apps.themes import services, store_services
from apps.themes.errors import ScannerUnavailable, ThemeUnavailable
from apps.themes.models import TenantThemeAllowance, TenantThemePin, Theme, ThemeUploadJob
from apps.themes.quarantine import get_quarantine

logger = logging.getLogger(__name__)

QUEUE = 'themes_uploads'
MAX_RETRIES = 8
BACKOFF_BASE_SECONDS = 30
BACKOFF_MAX_SECONDS = 600
JITTER_FRACTION = 0.1
QUARANTINE_MAX_AGE_HOURS = 24
STALE_JOB_HOURS = 25  # a queued/processing job older than this is dead: retries total well under an hour
LOOKUP_CHUNK = 500
# Errors worth another attempt: the scanner is down, or the database dropped the connection for a moment.
# Caveat: process_upload turns an unexpected error raised after the job is claimed (including a DB error during
# validation or commit) into a failed job with rule `internal-error`, so only DB errors from claiming or failing the job
# reach this task. That is deliberate (the job result is recorded); it is not changed here.
RETRYABLE = (ScannerUnavailable, OperationalError, InterfaceError)


def backoff_seconds(retries, jitter=None):
    """30 * 2**retries seconds, capped at 600, plus up to 10% jitter so a scanner outage does not make every
    waiting job retry in the same second."""
    base = min(BACKOFF_BASE_SECONDS * 2 ** retries, BACKOFF_MAX_SECONDS)
    extra = random.uniform(0, base * JITTER_FRACTION) if jitter is None else jitter
    return base + extra


def _fail_exhausted(job_id, exc):
    """Last retry used up: record it on the job (best effort: the database may be the thing that is down)."""
    rule, message = (('scanner-unavailable', 'The malware scanner was unavailable. Upload the theme again later.')
                     if isinstance(exc, ScannerUnavailable) else
                     ('internal-error', store_services.INTERNAL_ERROR))
    try:
        with schema_context(get_public_schema_name()):
            job = ThemeUploadJob.objects.select_related('tenant').filter(pk=job_id).first()
            if job is not None:
                store_services._fail(job, job.tenant, [store_services._error(rule, message)])
    except Exception as error:  # noqa: BLE001
        logger.error('Could not mark store theme upload job %s failed after its last retry (%s).', job_id,
                     type(error).__name__)


@shared_task(bind=True, name='themes.process_store_upload', queue=QUEUE, acks_late=True, max_retries=MAX_RETRIES)
def process_store_upload(self, job_id):
    try:
        store_services.process_upload(job_id)
    except RETRYABLE as exc:
        if self.request.retries >= self.max_retries:
            _fail_exhausted(job_id, exc)
            return
        raise self.retry(exc=exc, countdown=backoff_seconds(self.request.retries)) from exc


# --- daily: quarantine cleanup -------------------------------------------------------------------------------

def _statuses_by_key(keys):
    found = {}
    for start in range(0, len(keys), LOOKUP_CHUNK):
        chunk = keys[start:start + LOOKUP_CHUNK]
        found.update(ThemeUploadJob.objects.filter(quarantine_key__in=chunk).values_list('quarantine_key', 'status'))
    return found


def _fail_stale_jobs():
    """Mark jobs stuck queued/processing for over STALE_JOB_HOURS (a lost task, a worker that died, exhausted retries
    with the database down) failed with rule `stale`, so their keys are reaped like any failed job's."""
    cutoff = timezone.now() - timedelta(hours=STALE_JOB_HOURS)
    count = 0
    stuck = ThemeUploadJob.objects.filter(
        status__in=(ThemeUploadJob.STATUS_QUEUED, ThemeUploadJob.STATUS_PROCESSING), created_at__lte=cutoff)
    for job in stuck.select_related('tenant'):
        try:
            store_services._fail(job, job.tenant, [store_services._error(
                'stale', 'The upload did not finish in time. Upload the theme again.')])
            count += 1
        except Exception as error:  # noqa: BLE001
            logger.error('Could not fail stale store theme upload job %s (%s).', job.pk, type(error).__name__)
    return count


@shared_task(name='themes.cleanup_quarantine', queue=QUEUE)
def cleanup_quarantine():
    """Delete quarantined packages older than 24 h whose job failed (kept that long for support), whose job already
    finished (a best-effort delete that failed), or that have no job row at all (a crash between put and create).
    A key whose job is queued or processing is never deleted, unless the job is itself over 25 h old: such jobs are
    first marked failed (rule `stale`). Also removes `.tmp-*` files left by
    crashed uploads. Returns counts only."""
    quarantine = get_quarantine()
    deletable = (ThemeUploadJob.STATUS_FAILED, ThemeUploadJob.STATUS_SUCCEEDED)
    deleted = errors = temp_files = 0
    with schema_context(get_public_schema_name()):
        stale = _fail_stale_jobs()
        keys = quarantine.older_than(QUARANTINE_MAX_AGE_HOURS)
        statuses = _statuses_by_key(keys)
        for key in keys:
            if key in statuses and statuses[key] not in deletable:
                continue
            try:
                quarantine.delete(key)
                deleted += 1
            except Exception:  # noqa: BLE001  (the key is not logged: it contains a tenant id)
                errors += 1
        if hasattr(quarantine, 'stale_temp_files'):  # the S3 quarantine has no temp files
            for name in quarantine.stale_temp_files(QUARANTINE_MAX_AGE_HOURS):
                try:
                    quarantine.delete_temp(name)
                    temp_files += 1
                except Exception:  # noqa: BLE001
                    errors += 1
    logger.info('Quarantine cleanup: deleted=%d temp_files=%d stale_jobs=%d errors=%d', deleted, temp_files, stale,
                errors)
    return {'deleted': deleted, 'temp_files': temp_files, 'stale_jobs': stale, 'errors': errors}


# --- daily and on subscription change: entitlement enforcement ----------------------------------------------

def _fallback_version(tenant, pin):
    """The pin's previous version when it is a non-store, approved version this store is still allowed and the
    instance can serve; else None (clear the pin)."""
    previous = pin.previous_version
    if previous is None or previous.theme.tier == Theme.TIER_STORE or not previous.is_approved:
        return None
    if not TenantThemeAllowance.objects.filter(tenant=tenant, theme_id=previous.theme_id).exists():
        return None
    try:
        services.get_cache().ensure(previous)
    except ThemeUnavailable:
        return None
    return previous


@shared_task(name='themes.enforce_custom_theme_entitlements', queue=QUEUE)
def enforce_custom_theme_entitlements(tenant_id=None):
    """Move every store pinned to a store-tier theme whose subscription no longer has `themes.custom_themes` off it:
    to the pin's previous platform version when that is still valid, else to no pin (platform templates). has_feature
    already applies the tier's grace period, so a store in grace keeps its theme. Idempotent; one store failing does
    not stop the rest. Versions, files and allowances are kept, so regaining the feature brings the themes back."""
    from apps.dashboard.store_themes.constants import FEATURE
    from apps.subscriptions.resolver import has_feature
    moved = cleared = errors = 0  # a store that turned out to need nothing counts as none of them
    with schema_context(get_public_schema_name()):
        pins = TenantThemePin.objects.filter(version__theme__tier=Theme.TIER_STORE)
        if tenant_id is not None:
            pins = pins.filter(tenant_id=tenant_id)
        for pin_id in list(pins.order_by('pk').values_list('pk', flat=True)):
            try:
                pin = TenantThemePin.objects.select_related('tenant', 'previous_version__theme').filter(
                    pk=pin_id).first()
                if pin is None or has_feature(pin.tenant, FEATURE):
                    continue
                target = _fallback_version(pin.tenant, pin)
                outcome = services.system_repin(pin.tenant, target, reason=services.REASON_FEATURE_LOST)
                if outcome == services.REPIN_MOVED:
                    moved += 1
                elif outcome == services.REPIN_CLEARED:
                    cleared += 1
            except Exception as error:  # noqa: BLE001
                errors += 1
                logger.error('Entitlement enforcement failed for a store (%s).', type(error).__name__)
                logger.debug('Entitlement enforcement traceback.', exc_info=True)
    logger.info('Custom theme entitlement enforcement: moved=%d cleared=%d errors=%d', moved, cleared, errors)
    return {'moved': moved, 'cleared': cleared, 'errors': errors}

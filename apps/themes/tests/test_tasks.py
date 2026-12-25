"""Celery tasks for store themes (apps.themes.tasks). All data is obviously fake (ACME-TEST)."""
import os
import shutil
import time
from unittest import mock

from celery.exceptions import Retry
from django.db import InterfaceError, OperationalError
from django.test import SimpleTestCase, override_settings

from apps.dashboard.store_themes.constants import FEATURE
from apps.themes import services, store_services, tasks
from apps.themes.errors import NotAllowed, ScannerUnavailable
from apps.themes.models import TenantThemeAllowance, TenantThemePin, Theme, ThemeUploadJob, ThemeVersion
from apps.themes.quarantine import get_quarantine
from apps.themes.tests.helpers import FIXTURE_THEME
from apps.themes.tests.test_store_services import (CLEAN, SCAN, StoreServiceTestCase, enable_store, named_file,
                                                   set_entitlement, store_zip)
from apps.themes.testing import TEST_BROKER_URL, platform_superuser
from django_tenants.utils import schema_context

PROCESS = 'apps.themes.store_services.process_upload'


class EagerMixin:
    def setUp(self):
        super().setUp()
        eager = override_settings(CELERY_TASK_ALWAYS_EAGER=True, CELERY_TASK_EAGER_PROPAGATES=True)
        eager.enable()
        self.addCleanup(eager.disable)


class ProcessTaskTests(EagerMixin, StoreServiceTestCase):
    def test_task_is_on_the_uploads_queue_with_a_stable_name(self):
        self.assertEqual(tasks.process_store_upload.name, 'themes.process_store_upload')
        self.assertEqual(tasks.process_store_upload.queue, 'themes_uploads')
        self.assertTrue(tasks.process_store_upload.acks_late)
        self.assertEqual(tasks.process_store_upload.max_retries, 8)

    def test_runs_process_upload(self):
        job = self.upload()
        with mock.patch(SCAN, return_value=CLEAN):
            tasks.process_store_upload.apply(args=[str(job.pk)], throw=True)
        job.refresh_from_db()
        self.assertEqual(job.status, ThemeUploadJob.STATUS_SUCCEEDED, job.errors)

    def test_scanner_unavailable_retries_with_backoff_and_jitter(self):
        with mock.patch(PROCESS, side_effect=ScannerUnavailable('ACME-TEST down')), \
                mock.patch.object(tasks.process_store_upload, 'retry', side_effect=Retry()) as retry:
            result = tasks.process_store_upload.apply(args=['ACME-TEST-job'], throw=False)
        self.assertIsInstance(result.result, Retry)
        countdown = retry.call_args.kwargs['countdown']
        self.assertTrue(30 <= countdown <= 30 * 1.1 + 0.001, countdown)

    def test_backoff_doubles_and_is_capped(self):
        self.assertEqual([round(tasks.backoff_seconds(n, jitter=0)) for n in range(7)],
                         [30, 60, 120, 240, 480, 600, 600])
        self.assertLessEqual(tasks.backoff_seconds(8), 600 * 1.1 + 0.001)

    def test_retry_then_success(self):
        job = self.upload()
        calls = []
        real = store_services.process_upload

        def flaky(job_id):
            calls.append(job_id)
            if len(calls) < 3:
                raise ScannerUnavailable('ACME-TEST down')
            with mock.patch(SCAN, return_value=CLEAN):
                return real(job_id)

        with mock.patch(PROCESS, side_effect=flaky), override_settings(CELERY_TASK_EAGER_PROPAGATES=False):
            tasks.process_store_upload.apply(args=[str(job.pk)], throw=False)
        job.refresh_from_db()
        self.assertEqual(len(calls), 3)
        self.assertEqual(job.status, ThemeUploadJob.STATUS_SUCCEEDED, job.errors)

    def test_last_retry_marks_job_failed_scanner_unavailable(self):
        job = self.upload()
        with mock.patch(SCAN, side_effect=ScannerUnavailable('ACME-TEST down')), \
                mock.patch.object(tasks.process_store_upload, 'retry', side_effect=AssertionError('no retry left')), \
                self.assertLogs('primzel.audit'):
            result = tasks.process_store_upload.apply(args=[str(job.pk)], retries=8)
        self.assertTrue(result.successful(), result.result)
        job.refresh_from_db()
        self.assert_failed(job, 'scanner-unavailable')
        self.assertIsNotNone(job.finished_at)

    def test_every_attempt_until_the_last_retries(self):
        with mock.patch(PROCESS, side_effect=ScannerUnavailable('ACME-TEST down')), \
                mock.patch.object(tasks.process_store_upload, 'retry', side_effect=Retry()) as retry:
            tasks.process_store_upload.apply(args=['ACME-TEST-job'], retries=7, throw=False)
        retry.assert_called_once()

    def test_transient_db_error_retries(self):
        for error in (OperationalError('ACME-TEST'), InterfaceError('ACME-TEST')):
            with mock.patch(PROCESS, side_effect=error), \
                    mock.patch.object(tasks.process_store_upload, 'retry', side_effect=Retry()) as retry:
                tasks.process_store_upload.apply(args=['ACME-TEST-job'], throw=False)
            retry.assert_called_once()

    def test_other_errors_are_not_retried(self):
        with mock.patch(PROCESS, side_effect=ValueError('ACME-TEST')), \
                mock.patch.object(tasks.process_store_upload, 'retry') as retry:
            result = tasks.process_store_upload.apply(args=['ACME-TEST-job'], throw=False)
        retry.assert_not_called()
        self.assertIsInstance(result.result, ValueError)


class CleanupTests(EagerMixin, StoreServiceTestCase):
    def setUp(self):
        super().setUp()
        root = get_quarantine().root  # files outlive the per-test database rollback
        if root.is_dir():
            shutil.rmtree(root)

    def age(self, key, hours):
        path = get_quarantine()._path(key)
        stamp = time.time() - hours * 3600
        os.utime(path, (stamp, stamp))

    def job_with_status(self, status, hours=48):
        job = self.upload()
        ThemeUploadJob.objects.filter(pk=job.pk).update(status=status)
        self.age(job.quarantine_key, hours)
        return job

    def orphan(self, hours=48, tenant=None):
        key = get_quarantine().put((tenant or self.tenant).pk, named_file(b'PK\x03\x04ACME-TEST'), 1024)
        self.age(key, hours)
        return key

    def exists(self, key):
        try:
            get_quarantine().get(key)
        except Exception:
            return False
        return True

    def test_deletes_only_old_failed_and_orphan_keys(self):
        failed_old = self.job_with_status(ThemeUploadJob.STATUS_FAILED)
        failed_new = self.job_with_status(ThemeUploadJob.STATUS_FAILED, hours=1)
        queued = self.job_with_status(ThemeUploadJob.STATUS_QUEUED)
        processing = self.job_with_status(ThemeUploadJob.STATUS_PROCESSING)
        orphan_old = self.orphan()
        orphan_new = self.orphan(hours=1)
        result = tasks.cleanup_quarantine.apply(throw=True).result
        self.assertFalse(self.exists(failed_old.quarantine_key))
        self.assertFalse(self.exists(orphan_old))
        self.assertTrue(self.exists(failed_new.quarantine_key))
        self.assertTrue(self.exists(queued.quarantine_key))
        self.assertTrue(self.exists(processing.quarantine_key))
        self.assertTrue(self.exists(orphan_new))
        self.assertEqual(result['deleted'], 2)
        self.assertEqual(set(result), {'deleted', 'temp_files', 'stale_jobs', 'errors'})

    def test_jobs_stuck_over_25_hours_are_failed_stale_and_their_keys_deleted(self):
        from datetime import timedelta
        from django.utils import timezone
        stuck = {}
        for status in (ThemeUploadJob.STATUS_QUEUED, ThemeUploadJob.STATUS_PROCESSING):
            job = self.job_with_status(status)
            ThemeUploadJob.objects.filter(pk=job.pk).update(created_at=timezone.now() - timedelta(hours=26))
            stuck[status] = job
        recent = self.job_with_status(ThemeUploadJob.STATUS_PROCESSING)
        ThemeUploadJob.objects.filter(pk=recent.pk).update(created_at=timezone.now() - timedelta(hours=24))
        with self.assertLogs('primzel.audit'):
            result = tasks.cleanup_quarantine.apply(throw=True).result
        self.assertEqual(result['stale_jobs'], 2)
        for job in stuck.values():
            job.refresh_from_db()
            self.assert_failed(job, 'stale')
            self.assertFalse(self.exists(job.quarantine_key))
        recent.refresh_from_db()
        self.assertEqual(recent.status, ThemeUploadJob.STATUS_PROCESSING)
        self.assertTrue(self.exists(recent.quarantine_key))

    def test_other_tenants_orphan_is_also_reaped_but_jobs_are_matched_by_key(self):
        queued = self.job_with_status(ThemeUploadJob.STATUS_QUEUED)
        orphan = self.orphan(tenant=self.other)
        tasks.cleanup_quarantine.apply(throw=True)
        self.assertTrue(self.exists(queued.quarantine_key))
        self.assertFalse(self.exists(orphan))

    def test_stale_temp_files_are_reaped_and_fresh_ones_kept(self):
        root = get_quarantine().root / str(self.tenant.pk)
        root.mkdir(parents=True, exist_ok=True)
        old, new = root / '.tmp-acmetestold', root / '.tmp-acmetestnew'
        for path, hours in ((old, 48), (new, 1)):
            path.write_bytes(b'ACME-TEST')
            stamp = time.time() - hours * 3600
            os.utime(path, (stamp, stamp))
        result = tasks.cleanup_quarantine.apply(throw=True).result
        self.assertFalse(old.exists())
        self.assertTrue(new.exists())
        self.assertEqual(result['temp_files'], 1)

    def test_logs_counts_only(self):
        self.orphan()
        with self.assertLogs('apps.themes.tasks', 'INFO') as logs:
            tasks.cleanup_quarantine.apply(throw=True)
        text = '\n'.join(logs.output)
        self.assertIn('deleted=1', text)
        self.assertNotIn('.zip', text)
        self.assertNotIn(f'{self.tenant.pk}/', text)

    def test_one_delete_failing_does_not_stop_the_rest(self):
        first, second = self.orphan(), self.orphan()
        real = get_quarantine().__class__.delete
        calls = []

        def flaky(this, key):
            calls.append(key)
            if len(calls) == 1:
                raise OSError('ACME-TEST')
            return real(this, key)

        with mock.patch.object(get_quarantine().__class__, 'delete', flaky):
            result = tasks.cleanup_quarantine.apply(throw=True).result
        self.assertEqual((result['deleted'], result['errors']), (1, 1))


class EnforcementTests(EagerMixin, StoreServiceTestCase):
    def setUp(self):
        super().setUp()
        self.platform = self.install_theme(FIXTURE_THEME, tenant=self.tenant)
        self.platform_b = self.install_theme(FIXTURE_THEME, tenant=self.other)
        from apps.subscriptions.testing import put_on_unlimited_tier
        put_on_unlimited_tier(self.other)  # overrides only count for stores with a subscription
        self.store_version = self.approved_store_version(self.tenant, 'acme-test-store-theme')
        self.store_version_b = self.approved_store_version(self.other, 'acme-test-store-b')

    def approved_store_version(self, tenant, name):
        theme = Theme.objects.create(name=f's{tenant.pk}-{name}', display_name=name, tier=Theme.TIER_STORE,
                                     owner_tenant=tenant)
        version = ThemeVersion.objects.create(theme=theme, version='1.0.0', manifest={'name': theme.name},
                                              sha256='0' * 64, key_id='acme-test-key-store',
                                              status=ThemeVersion.STATUS_APPROVED)
        TenantThemeAllowance.objects.get_or_create(tenant=tenant, theme=theme)
        return version

    def pin_store(self, tenant, store_version, previous=None):
        return TenantThemePin.objects.create(tenant=tenant, version=store_version, previous_version=previous)

    def pin_of(self, tenant):
        return TenantThemePin.objects.filter(tenant=tenant).first()

    def test_feature_off_moves_pin_to_previous_platform_version(self):
        self.pin_store(self.tenant, self.store_version, previous=self.platform)
        set_entitlement(self.tenant, FEATURE, False)
        with self.assertLogs('primzel.audit') as logs:
            tasks.enforce_custom_theme_entitlements.apply(throw=True)
        pin = self.pin_of(self.tenant)
        self.assertEqual(pin.version_id, self.platform.pk)
        self.assertEqual(pin.previous_version_id, self.store_version.pk)
        self.assertIsNone(pin.changed_by_id)
        self.assertEqual(pin.lock_version, 2)
        line = next(line for line in logs.output if 'action=entitlement_unpin' in line)
        self.assertIn('user_id=None', line)
        self.assertIn('result=ok', line)
        self.assertIn(f'tenant_schema={self.tenant.schema_name}', line)
        self.assertIn('reason=feature_lost', line)
        self.assertIn(f'theme={self.store_version.theme.name} version=1.0.0', line)
        self.assertIn(f'to_theme={self.platform.theme.name} to_version={self.platform.version}', line)
        self.assertEqual(Theme.objects.get(pk=self.store_version.theme_id).tier, Theme.TIER_STORE)
        self.assertTrue(TenantThemeAllowance.objects.filter(tenant=self.tenant,
                                                            theme=self.store_version.theme).exists())

    def test_no_previous_version_deletes_the_pin(self):
        self.pin_store(self.tenant, self.store_version)
        set_entitlement(self.tenant, FEATURE, False)
        with self.assertLogs('primzel.audit') as logs:
            tasks.enforce_custom_theme_entitlements.apply(throw=True)
        self.assertIsNone(self.pin_of(self.tenant))
        self.assertIn('to_theme=- to_version=-', '\n'.join(logs.output))
        self.assertTrue(ThemeVersion.objects.filter(pk=self.store_version.pk).exists())

    def test_previous_version_that_is_store_tier_deletes_the_pin(self):
        other_store = ThemeVersion.objects.create(
            theme=self.store_version.theme, version='0.9.0', manifest={}, sha256='1' * 64, key_id='k',
            status=ThemeVersion.STATUS_APPROVED)
        self.pin_store(self.tenant, self.store_version, previous=other_store)
        set_entitlement(self.tenant, FEATURE, False)
        with self.assertLogs('primzel.audit'):
            tasks.enforce_custom_theme_entitlements.apply(throw=True)
        self.assertIsNone(self.pin_of(self.tenant))

    def test_previous_version_not_approved_or_not_allowed_deletes_the_pin(self):
        self.pin_store(self.tenant, self.store_version, previous=self.platform)
        set_entitlement(self.tenant, FEATURE, False)
        TenantThemeAllowance.objects.filter(tenant=self.tenant, theme=self.platform.theme).delete()
        with self.assertLogs('primzel.audit'):
            tasks.enforce_custom_theme_entitlements.apply(throw=True)
        self.assertIsNone(self.pin_of(self.tenant))
        self.pin_store(self.tenant, self.store_version, previous=self.platform)
        TenantThemeAllowance.objects.create(tenant=self.tenant, theme=self.platform.theme)
        ThemeVersion.objects.filter(pk=self.platform.pk).update(status=ThemeVersion.STATUS_REVOKED)
        with self.assertLogs('primzel.audit'):
            tasks.enforce_custom_theme_entitlements.apply(throw=True)
        self.assertIsNone(self.pin_of(self.tenant))

    def test_leaves_other_stores_and_entitled_stores_alone(self):
        self.pin_store(self.tenant, self.store_version, previous=self.platform)
        self.pin_store(self.other, self.store_version_b, previous=self.platform_b)
        set_entitlement(self.tenant, FEATURE, False)
        set_entitlement(self.other, FEATURE, True)
        with self.assertLogs('primzel.audit'):
            tasks.enforce_custom_theme_entitlements.apply(throw=True)
        self.assertEqual(self.pin_of(self.tenant).version_id, self.platform.pk)
        untouched = self.pin_of(self.other)
        self.assertEqual((untouched.version_id, untouched.lock_version), (self.store_version_b.pk, 1))

    def test_tenant_id_limits_the_run_to_one_store(self):
        self.pin_store(self.tenant, self.store_version, previous=self.platform)
        self.pin_store(self.other, self.store_version_b, previous=self.platform_b)
        set_entitlement(self.tenant, FEATURE, False)
        set_entitlement(self.other, FEATURE, False)
        with self.assertLogs('primzel.audit'):
            tasks.enforce_custom_theme_entitlements.apply(kwargs={'tenant_id': self.tenant.pk}, throw=True)
        self.assertEqual(self.pin_of(self.tenant).version_id, self.platform.pk)
        self.assertEqual(self.pin_of(self.other).version_id, self.store_version_b.pk)

    def test_idempotent_and_platform_pins_untouched(self):
        self.pin_store(self.tenant, self.store_version, previous=self.platform)
        set_entitlement(self.tenant, FEATURE, False)
        with self.assertLogs('primzel.audit'):
            tasks.enforce_custom_theme_entitlements.apply(throw=True)
        first = self.pin_of(self.tenant)
        snapshot = (first.version_id, first.previous_version_id, first.lock_version)
        with self.assertNoLogs('primzel.audit', 'INFO'):
            tasks.enforce_custom_theme_entitlements.apply(throw=True)
        second = self.pin_of(self.tenant)
        self.assertEqual((second.version_id, second.previous_version_id, second.lock_version), snapshot)

    def test_one_failing_store_does_not_stop_the_others(self):
        self.pin_store(self.tenant, self.store_version, previous=self.platform)
        self.pin_store(self.other, self.store_version_b, previous=self.platform_b)
        set_entitlement(self.tenant, FEATURE, False)
        set_entitlement(self.other, FEATURE, False)
        real = services.system_repin

        def flaky(tenant, version, **kwargs):
            if tenant.pk == self.tenant.pk or tenant.pk < self.other.pk:
                raise RuntimeError('ACME-TEST')
            return real(tenant, version, **kwargs)

        with mock.patch('apps.themes.services.system_repin', flaky), self.assertLogs('primzel.audit'):
            result = tasks.enforce_custom_theme_entitlements.apply(throw=True).result
        self.assertEqual(self.pin_of(self.other).version_id, self.platform_b.pk)
        self.assertEqual(result['errors'], 1)

    def repin(self, target, tenant=None):
        with schema_context('public'):
            return services.system_repin(tenant or self.tenant, target, reason='feature_lost')

    def test_system_repin_refuses_store_tier_target(self):
        self.pin_store(self.tenant, self.store_version, previous=self.platform)
        set_entitlement(self.tenant, FEATURE, False)
        other_store = self.approved_store_version(self.tenant, 'acme-test-second')
        with self.assertRaises(NotAllowed), self.assertLogs('primzel.audit') as logs:
            self.repin(other_store)
        self.assertIn('result=denied', logs.output[0])
        self.assertEqual(self.pin_of(self.tenant).version_id, self.store_version.pk)

    def test_system_repin_refuses_unapproved_or_unallowed_targets(self):
        self.pin_store(self.tenant, self.store_version, previous=self.platform)
        set_entitlement(self.tenant, FEATURE, False)
        ThemeVersion.objects.filter(pk=self.platform.pk).update(status=ThemeVersion.STATUS_REVOKED)
        self.platform.refresh_from_db()
        with self.assertRaises(NotAllowed), self.assertLogs('primzel.audit'):
            self.repin(self.platform)
        ThemeVersion.objects.filter(pk=self.platform.pk).update(status=ThemeVersion.STATUS_APPROVED)
        self.platform.refresh_from_db()
        TenantThemeAllowance.objects.filter(tenant=self.tenant, theme=self.platform.theme).delete()
        with self.assertRaises(NotAllowed), self.assertLogs('primzel.audit'):
            self.repin(self.platform)
        self.assertEqual(self.pin_of(self.tenant).version_id, self.store_version.pk)

    def test_system_repin_refuses_to_run_inside_a_request(self):
        self.pin_store(self.tenant, self.store_version, previous=self.platform)
        set_entitlement(self.tenant, FEATURE, False)
        with self.assertRaises(NotAllowed), self.assertLogs('primzel.audit') as logs:
            services.system_repin(self.tenant, None, reason='feature_lost')  # connection is on the store schema
        self.assertIn('result=denied', logs.output[0])
        self.assertEqual(self.pin_of(self.tenant).version_id, self.store_version.pk)

    def test_system_repin_leaves_a_non_store_pin_alone(self):
        TenantThemePin.objects.create(tenant=self.tenant, version=self.platform)
        set_entitlement(self.tenant, FEATURE, False)
        self.assertEqual(self.repin(None), services.REPIN_NOOP)
        self.assertEqual(self.pin_of(self.tenant).version_id, self.platform.pk)

    def test_feature_regained_under_the_lock_changes_nothing(self):
        self.pin_store(self.tenant, self.store_version, previous=self.platform)
        set_entitlement(self.tenant, FEATURE, False)
        # The task sees the feature off; by the time the pin is locked it is back.
        with mock.patch('apps.subscriptions.resolver.has_feature', side_effect=[False, True]):
            result = tasks.enforce_custom_theme_entitlements.apply(throw=True).result
        pin = self.pin_of(self.tenant)
        self.assertEqual((pin.version_id, pin.lock_version), (self.store_version.pk, 1))
        self.assertEqual((result['moved'], result['cleared']), (0, 0))

    def test_noop_is_not_counted_as_cleared(self):
        self.pin_store(self.tenant, self.store_version)
        set_entitlement(self.tenant, FEATURE, False)
        with mock.patch('apps.themes.services.system_repin', return_value=services.REPIN_NOOP):
            result = tasks.enforce_custom_theme_entitlements.apply(throw=True).result
        self.assertEqual((result['moved'], result['cleared']), (0, 0))

    def test_store_in_grace_keeps_its_store_theme(self):
        import datetime
        from apps.subscriptions.models import TenantSubscription
        today = datetime.date.today()
        self.pin_store(self.tenant, self.store_version, previous=self.platform)
        TenantSubscription.objects.filter(tenant=self.tenant).update(
            current_period_end=today - datetime.timedelta(days=2), grace_until=today + datetime.timedelta(days=5))
        from django.core.cache import cache
        cache.clear()
        with self.assertNoLogs('primzel.audit', 'INFO'):
            tasks.enforce_custom_theme_entitlements.apply(throw=True)
        self.assertEqual(self.pin_of(self.tenant).version_id, self.store_version.pk)
        # Grace over: the legacy tier's feature no longer applies (fallback tier has none) and the pin moves.
        TenantSubscription.objects.filter(tenant=self.tenant).update(grace_until=today - datetime.timedelta(days=1))
        cache.clear()
        with self.assertLogs('primzel.audit'):
            tasks.enforce_custom_theme_entitlements.apply(throw=True)
        self.assertEqual(self.pin_of(self.tenant).version_id, self.platform.pk)


class SignalTests(StoreServiceTestCase):
    def test_tenant_level_change_enqueues_for_that_tenant_on_commit(self):
        with mock.patch('apps.themes.tasks.enforce_custom_theme_entitlements.delay') as delay, \
                self.captureOnCommitCallbacks(execute=True):
            set_entitlement(self.tenant, FEATURE, False)
            delay.assert_not_called()  # only after commit
        delay.assert_called_once_with(tenant_id=self.tenant.pk)

    def test_tier_level_change_enqueues_for_all_tenants(self):
        from apps.subscriptions.models import Tier
        tier = Tier.objects.first()
        with mock.patch('apps.themes.tasks.enforce_custom_theme_entitlements.delay') as delay, \
                self.captureOnCommitCallbacks(execute=True):
            tier.save()
        delay.assert_called_once_with()

    def test_enqueue_failure_never_raises(self):
        with mock.patch('apps.themes.tasks.enforce_custom_theme_entitlements.delay',
                        side_effect=OSError('ACME-TEST broker down')), \
                self.assertLogs('apps.themes.signals', 'ERROR'):
            with self.captureOnCommitCallbacks(execute=True):
                set_entitlement(self.tenant, FEATURE, False)

    def test_unrelated_entitlement_does_not_enqueue(self):
        with mock.patch('apps.themes.tasks.enforce_custom_theme_entitlements.delay') as delay, \
                self.captureOnCommitCallbacks(execute=True):
            set_entitlement(self.tenant, 'themes.custom_themes_max', 3)
        delay.assert_not_called()


class TestRunCeleryIsolationTests(SimpleTestCase):
    """ThemeAwareTestRunner keeps tasks queued by tests inside the test process: a task sent here must never reach a
    real broker, where a developer's worker would run it against the real database."""

    def test_the_test_run_uses_the_in_memory_broker(self):
        from e_store_primzel.settings.celery import celery_app
        self.assertEqual(celery_app.conf.broker_url, TEST_BROKER_URL)
        with celery_app.connection_for_write() as connection:
            self.assertEqual(connection.transport_cls, 'memory')

    def test_a_queued_task_stays_in_the_test_process(self):
        from e_store_primzel.settings.celery import celery_app
        result = tasks.enforce_custom_theme_entitlements.delay(tenant_id=-1)
        queued = []  # earlier tests in this process may have queued tasks too: they are in the same memory queue
        with celery_app.connection_for_write() as connection:
            queue = connection.SimpleQueue(tasks.QUEUE)
            while len(queue):
                message = queue.get(timeout=1)
                queued.append(message.headers['id'])
                message.ack()
        self.assertIn(result.id, queued)

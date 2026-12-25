"""Final review, Important 5 and 6: store offboarding (`theme purge_store`) and the incident kill switch (`theme
takedown`, StoreThemeReview admin). Public schema only, platform permission, synchronous, audited (IR-4, AU-2, MP-6).
All data is obviously fake (ACME-TEST)."""
import io
import shutil
import tempfile
from io import StringIO
from pathlib import Path
from unittest import mock

from django.core.exceptions import PermissionDenied
from django.core.management import CommandError, call_command
from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django_tenants.utils import schema_context

from apps.dashboard.store_themes.constants import FEATURE
from apps.themes import operations, store_services
from apps.themes.errors import NotAllowed
from apps.themes.models import (TenantThemeAllowance, TenantThemePin, Theme, ThemeUploadJob, ThemeVersion,
                                store_theme_name)
from apps.themes.quarantine import get_quarantine
from apps.themes.store import get_store
from apps.themes.testing import platform_superuser
from apps.themes.tests.test_store_resolver import StoreResolverTestCase
from apps.themes.tests.test_review_admin import ReviewAdminTestCase
from apps.themes.tests.test_store_services import fake_user, set_entitlement


class OperationsTestCase(StoreResolverTestCase):
    def setUp(self):
        super().setUp()
        self.asset_root = Path(tempfile.mkdtemp(prefix='acme-test-assets-'))
        self.addCleanup(shutil.rmtree, self.asset_root, True)
        target = override_settings(THEME_ASSET_TARGET='file://' + str(self.asset_root))
        target.enable()
        self.addCleanup(target.disable)

    def approve(self, version):
        with schema_context('public'), self.captureOnCommitCallbacks(execute=True), self.assertLogs('primzel.audit'):
            store_services.approve_store(version, user=platform_superuser())
        version.refresh_from_db()
        return version

    def published(self, version):
        return (self.asset_root / version.theme.name / version.version).exists()


class TakedownTests(OperationsTestCase):
    def setUp(self):
        super().setUp()
        self.live = self.approve(self.store_version(status=ThemeVersion.STATUS_SUBMITTED))
        TenantThemePin.objects.create(tenant=self.tenant, version=self.live, previous_version=self.v1)
        TenantThemeAllowance.objects.get_or_create(tenant=self.tenant, theme=self.v1.theme)
        self.assertTrue(self.published(self.live))

    def test_takedown_repins_revokes_and_unpublishes(self):
        with schema_context('public'), self.assertLogs('primzel.audit') as logs:
            result = operations.takedown(self.live, user=platform_superuser(), reason='ACME-TEST incident')
        pin = TenantThemePin.objects.get(tenant=self.tenant)
        self.assertEqual(pin.version_id, self.v1.pk)  # the previous platform version
        self.assertIsNone(pin.previous_version_id)
        self.live.refresh_from_db()
        self.assertEqual(self.live.status, ThemeVersion.STATUS_REVOKED)
        self.assertEqual(self.live.review_note, 'ACME-TEST incident')
        self.assertFalse(self.published(self.live))
        self.assertTrue(result.assets_removed)
        actions = ' '.join(logs.output)
        for action in ('action=takedown_repin', 'action=takedown ', 'action=unpublish_assets'):
            self.assertIn(action, actions)
        self.assertNotIn('ACME-TEST incident', actions)  # free text never in the audit line

    def test_takedown_clears_the_pin_without_a_platform_previous_version(self):
        TenantThemePin.objects.filter(tenant=self.tenant).update(previous_version=None)
        with schema_context('public'), self.assertLogs('primzel.audit'):
            operations.takedown(self.live, user=platform_superuser(), reason='ACME-TEST incident')
        self.assertFalse(TenantThemePin.objects.filter(tenant=self.tenant).exists())

    def test_takedown_of_a_previous_version_drops_it_from_rollback(self):
        newer = self.approve(self.store_version('1.1.0', ThemeVersion.STATUS_SUBMITTED))
        TenantThemePin.objects.filter(tenant=self.tenant).update(version=newer, previous_version=self.live)
        with schema_context('public'), self.assertLogs('primzel.audit'):
            operations.takedown(self.live, user=platform_superuser(), reason='ACME-TEST incident')
        pin = TenantThemePin.objects.get(tenant=self.tenant)
        self.assertEqual((pin.version_id, pin.previous_version_id), (newer.pk, None))

    def test_store_schema_and_non_platform_users_are_refused(self):
        with self.assertLogs('primzel.audit'), self.assertRaises(PermissionDenied):
            operations.takedown(self.live, user=platform_superuser(), reason='ACME-TEST')  # store schema
        with schema_context('public'), self.assertLogs('primzel.audit'), self.assertRaises(PermissionDenied):
            operations.takedown(self.live, user=fake_user(99), reason='ACME-TEST')
        self.live.refresh_from_db()
        self.assertEqual(self.live.status, ThemeVersion.STATUS_APPROVED)

    def test_platform_versions_cannot_be_taken_down_here(self):
        with schema_context('public'), self.assertLogs('primzel.audit'), self.assertRaises(NotAllowed):
            operations.takedown(self.v1, user=platform_superuser(), reason='ACME-TEST')

    def test_management_command(self):
        out = StringIO()
        with self.assertLogs('primzel.audit'):
            call_command('theme', 'takedown', '--version', str(self.live.pk), '--reason', 'ACME-TEST incident',
                         stdout=out)
        self.assertIn('Revoked theme version', out.getvalue())
        self.assertFalse(self.published(self.live))
        self.live.refresh_from_db()
        self.assertEqual(self.live.status, ThemeVersion.STATUS_REVOKED)

    def test_shopper_page_stops_serving_it_on_the_next_request(self):
        from apps.themes.resolver import resolve
        from apps.themes.tests.test_store_resolver import make_request
        self.assertEqual(resolve(make_request()).pk, self.live.pk)
        with schema_context('public'), self.assertLogs('primzel.audit'):
            operations.takedown(self.live, user=platform_superuser(), reason='ACME-TEST incident')
        self.assertEqual(resolve(make_request()).pk, self.v1.pk)


class PurgeStoreTests(OperationsTestCase):
    def setUp(self):
        super().setUp()
        self.setup_other_subscription()
        self.mine = self.approve(self.store_version(status=ThemeVersion.STATUS_SUBMITTED))
        self.pending = self.store_version('1.1.0')
        TenantThemePin.objects.create(tenant=self.tenant, version=self.mine)
        # Store B: rows written directly (its schema is not built in this test), plus a package and a quarantined file.
        with schema_context('public'):
            theme = Theme.objects.create(name=store_theme_name(self.other, 'acme-test-b'), display_name='ACME-TEST B',
                                         tier=Theme.TIER_STORE, owner_tenant=self.other)
            self.theirs = ThemeVersion.objects.create(theme=theme, version='1.0.0', manifest={}, sha256='0' * 64,
                                                      key_id='acme-test-key-b')
            self.their_key = get_quarantine().put(self.other.pk, io.BytesIO(b'PK\x03\x04ACME-TEST'), 64)
            self.their_job = ThemeUploadJob.objects.create(tenant=self.other, quarantine_key=self.their_key)
        get_store().put(theme.name, '1.0.0', b'ACME-TEST package', b'ACME-TEST signature')
        self.addCleanup(get_store().delete, theme.name, '1.0.0')
        self.leftover = get_quarantine().put(self.tenant.pk, io.BytesIO(b'PK\x03\x04ACME-TEST'), 64)
        set_entitlement(self.tenant, FEATURE, False)  # offboarding: custom themes are turned off first

    def purge(self, **kwargs):
        """purge_store on the public schema, running its on-commit file step (the test's transaction never commits)."""
        with schema_context('public'), self.captureOnCommitCallbacks(execute=True):
            return operations.purge_store(self.tenant, user=platform_superuser(), dry_run=False, **kwargs)

    def their_files_and_rows_are_untouched(self):
        self.assertTrue(ThemeVersion.objects.for_store(self.other).filter(pk=self.theirs.pk).exists())
        self.assertTrue(ThemeUploadJob.objects.filter(pk=self.their_job.pk).exists())
        self.assertTrue(get_store().exists(self.theirs.theme.name, self.theirs.version))
        self.assertIn(self.their_key, get_quarantine().keys_for_tenant(self.other.pk))

    def test_dry_run_changes_nothing(self):
        with schema_context('public'), self.assertLogs('primzel.audit'):
            plan = operations.purge_store(self.tenant, user=platform_superuser(), dry_run=True)
        self.assertEqual(sorted(plan.versions), sorted([(self.mine.theme.name, '1.0.0'), (self.mine.theme.name,
                                                                                          '1.1.0')]))
        self.assertIn(self.leftover, plan.quarantine_keys)
        self.assertEqual(plan.pin, 'clear')
        self.assertTrue(ThemeVersion.objects.for_store(self.tenant).exists())
        self.assertTrue(self.published(self.mine))

    def test_purge_removes_rows_and_files_of_that_store_only(self):
        store = get_store()
        name = self.mine.theme.name
        published = self.asset_root / name / '1.0.0'
        self.assertTrue(published.exists())
        with self.assertLogs('primzel.audit') as logs:
            self.purge()
        self.assertFalse(Theme.objects.for_store(self.tenant).exists())
        self.assertFalse(ThemeVersion.objects.for_store(self.tenant).exists())
        self.assertFalse(ThemeUploadJob.objects.for_store(self.tenant).exists())
        self.assertFalse(TenantThemePin.objects.filter(tenant=self.tenant).exists())
        self.assertFalse(published.exists())
        self.assertFalse(store.exists(name, '1.0.0'))
        self.assertFalse(store.exists(name, '1.1.0'))
        self.assertEqual(get_quarantine().keys_for_tenant(self.tenant.pk), [])
        self.their_files_and_rows_are_untouched()
        # The platform theme is untouched.
        self.assertTrue(ThemeVersion.objects.filter(pk=self.v1.pk).exists())
        joined = ' '.join(logs.output)
        for action in ('action=purge_version', 'action=purge_job', 'action=purge_unpin', 'action=purge_store'):
            self.assertIn(action, joined)

    def test_command_needs_yes_and_runs_dry(self):
        with self.assertRaises(CommandError):
            call_command('theme', 'purge_store', '--schema', self.tenant.schema_name, stdout=StringIO())
        out = StringIO()
        with self.assertLogs('primzel.audit'):
            call_command('theme', 'purge_store', '--schema', self.tenant.schema_name, '--dry-run', stdout=out)
        self.assertIn('Would remove theme version', out.getvalue())
        self.assertTrue(ThemeVersion.objects.for_store(self.tenant).exists())
        with self.assertLogs('primzel.audit'), self.captureOnCommitCallbacks(execute=True):
            call_command('theme', 'purge_store', '--schema', self.tenant.schema_name, '--yes', stdout=StringIO())
        self.assertFalse(ThemeVersion.objects.for_store(self.tenant).exists())
        self.assertTrue(ThemeVersion.objects.for_store(self.other).exists())

    def test_feature_on_is_refused_unless_forced(self):
        set_entitlement(self.tenant, FEATURE, True)
        with self.assertLogs('primzel.audit') as logs, self.assertRaises(NotAllowed):
            self.purge()
        self.assertIn('result=feature_on', ' '.join(logs.output))
        self.assertTrue(ThemeVersion.objects.for_store(self.tenant).exists())
        self.assertTrue(self.published(self.mine))
        with self.assertRaises(CommandError):
            call_command('theme', 'purge_store', '--schema', self.tenant.schema_name, '--yes', stdout=StringIO())
        with self.assertLogs('primzel.audit') as logs:
            self.purge(force_feature_on=True)
        self.assertFalse(ThemeVersion.objects.for_store(self.tenant).exists())
        self.assertIn(',forced', ' '.join(logs.output))

    def test_files_are_removed_only_after_the_rows_commit(self):
        name = self.mine.theme.name
        with schema_context('public'), self.captureOnCommitCallbacks(execute=False) as callbacks:
            operations.purge_store(self.tenant, user=platform_superuser(), dry_run=False)
        self.assertFalse(ThemeVersion.objects.for_store(self.tenant).exists())  # rows gone in the transaction
        self.assertTrue((self.asset_root / name / '1.0.0').exists())
        self.assertTrue(get_store().exists(name, '1.0.0'))  # files wait for the commit
        self.assertIn(self.leftover, get_quarantine().keys_for_tenant(self.tenant.pk))
        self.assertEqual(len(callbacks), 1)
        with self.assertLogs('primzel.audit'):
            callbacks[0]()
        self.assertFalse(get_store().exists(name, '1.0.0'))
        self.assertFalse((self.asset_root / name / '1.0.0').exists())

    def test_a_failed_purge_leaves_every_row_and_file(self):
        name = self.mine.theme.name
        with mock.patch('apps.themes.operations.TenantThemeAllowance.objects.filter',
                        side_effect=RuntimeError('ACME-TEST')), \
                self.assertLogs('primzel.audit') as logs, self.assertRaises(RuntimeError):
            self.purge()
        self.assertIn('result=error', ' '.join(logs.output))
        self.assertTrue(ThemeVersion.objects.for_store(self.tenant).filter(pk=self.mine.pk).exists())
        self.assertTrue(ThemeUploadJob.objects.for_store(self.tenant).exists())
        self.assertTrue(TenantThemePin.objects.filter(tenant=self.tenant).exists())
        self.assertTrue((self.asset_root / name / '1.0.0').exists())
        self.assertTrue(get_store().exists(name, '1.0.0'))
        self.assertIn(self.leftover, get_quarantine().keys_for_tenant(self.tenant.pk))

    def test_purge_holds_the_tenant_lock_the_upload_commit_takes_before_any_change(self):
        lock = 'FROM "multitenancy_tenant"'
        with CaptureQueriesContext(connection) as purge_queries, self.assertLogs('primzel.audit'):
            self.purge()
        sql = [q['sql'] for q in purge_queries.captured_queries]
        first_lock = next(i for i, q in enumerate(sql) if lock in q and 'FOR UPDATE' in q)
        first_change = next(i for i, q in enumerate(sql) if q.startswith(('DELETE', 'UPDATE', 'INSERT')))
        self.assertLess(first_lock, first_change)
        # store_services._commit takes the same row lock before it writes a theme version, so the two serialise.
        set_entitlement(self.tenant, FEATURE, True)
        job = self.upload()
        with CaptureQueriesContext(connection) as commit_queries:
            self.process(job)
        sql = [q['sql'] for q in commit_queries.captured_queries]
        commit_lock = next(i for i, q in enumerate(sql) if lock in q and 'FOR UPDATE' in q)
        version_insert = next(i for i, q in enumerate(sql) if q.startswith('INSERT INTO "themes_themeversion"'))
        self.assertLess(commit_lock, version_insert)

    def test_an_upload_commit_that_waited_on_the_lock_finds_its_job_gone(self):
        set_entitlement(self.tenant, FEATURE, True)
        job = self.upload()
        with self.assertLogs('primzel.audit'):
            self.purge(force_feature_on=True)  # the job row goes with the purge
        with self.assertLogs('apps.themes.store_services', 'WARNING'):
            self.assertFalse(store_services._commit(job.pk, self.tenant, mock.Mock(name='ACME-TEST')))
        self.assertFalse(ThemeVersion.objects.for_store(self.tenant).exists())

    def test_store_schema_is_refused(self):
        with self.assertLogs('primzel.audit'), self.assertRaises(PermissionDenied):
            operations.purge_store(self.tenant, user=platform_superuser(), dry_run=False)
        self.assertTrue(ThemeVersion.objects.for_store(self.tenant).exists())


class AdminTakedownTests(ReviewAdminTestCase):
    """The StoreThemeReview admin action: POST only, platform reviewer only, store-tier versions only."""

    def setUp(self):
        super().setUp()
        self.approved = self.make_version('0.9.0', ThemeVersion.STATUS_APPROVED)

    def test_reviewer_takes_a_version_down(self):
        with self.assertLogs('primzel.audit') as logs:
            response = self.call(self.url('takedown', self.approved.pk), self.reviewer, 'post',
                                 {'reason': 'ACME-TEST incident'})
        self.assertEqual(response.status_code, 302)
        self.approved.refresh_from_db()
        self.assertEqual(self.approved.status, ThemeVersion.STATUS_REVOKED)
        self.assertIn('action=takedown ', ' '.join(logs.output))

    def test_get_staff_without_permission_and_platform_versions_are_refused(self):
        self.assertEqual(self.call(self.url('takedown', self.approved.pk), self.reviewer).status_code, 405)
        with self.assertRaises(PermissionDenied):
            self.call(self.url('takedown', self.approved.pk), self.plain_staff, 'post', {'reason': 'ACME-TEST'})
        platform = Theme.objects.create(name='acme-test-platform-td', display_name='ACME-TEST',
                                        tier=Theme.TIER_PLATFORM)
        platform_version = self.make_version('1.0.0', ThemeVersion.STATUS_APPROVED, theme=platform)
        response = self.call(self.url('takedown', platform_version.pk), self.reviewer, 'post',
                             {'reason': 'ACME-TEST'})
        self.assertEqual(response.status_code, 404)
        self.approved.refresh_from_db()
        self.assertEqual(self.approved.status, ThemeVersion.STATUS_APPROVED)

    def test_a_reason_is_required(self):
        response = self.call(self.url('takedown', self.approved.pk), self.reviewer, 'post', {'reason': ''})
        self.assertEqual(response.status_code, 400)
        self.approved.refresh_from_db()
        self.assertEqual(self.approved.status, ThemeVersion.STATUS_APPROVED)

"""Store-uploaded theme services (apps.themes.store_services). All data is obviously fake (ACME-TEST)."""
import datetime
import io
import json
import shutil
import tempfile
import zipfile
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.http import Http404
from django.test import override_settings
from django_tenants.utils import schema_context

from apps.dashboard.configurable_menu.tests.utils import TenantTestCase
from apps.dashboard.store_themes.constants import (FEATURE, LIMIT_MAX_BYTES, LIMIT_THEMES_MAX,
                                                   LIMIT_UPLOADS_PER_HOUR, LIMIT_VERSIONS_KEPT, PERM_PUBLISH,
                                                   PERM_UPLOAD)
from apps.themes import services, store_services
from apps.themes.errors import LimitExceeded, NotAllowed, ScannerUnavailable, UploadRejected
from apps.themes.models import (TenantThemeAllowance, TenantThemePin, Theme, ThemeUploadJob, ThemeVersion,
                                store_theme_name)
from apps.themes.quarantine import get_quarantine
from apps.themes.scan import ScanResult
from apps.themes.testing import ThemeTestMixin, platform_superuser
from multitenancy.models import Tenant

FIXTURE = Path(__file__).parent / 'fixtures' / 'acme-test-store-theme'
FIXTURE_TAGS = ['currency_filters', 'i18n', 'image_tags', 'menu_tags', 'static']
CLEAN = ScanResult(clean=True, signature=None)
INFECTED = ScanResult(clean=False, signature='ACME-TEST-Signature')
EVIL_NAME = 'ACME-TEST-evil-<script>.zip'
SCAN = 'apps.themes.store_services.scan_package'
DELAY = 'apps.themes.tasks.process_store_upload.delay'


def store_zip(version='1.0.0', name='acme-test-store-theme', extra=None, tier='store'):
    """Upload bytes made from the fixture store theme, with every library its templates load declared."""
    entries = {}
    for path in sorted(FIXTURE.rglob('*')):
        if path.is_file() and path.name != 'theme.json':
            entries[path.relative_to(FIXTURE).as_posix()] = path.read_bytes()
    manifest = json.loads((FIXTURE / 'theme.json').read_text())
    manifest.update(name=name, version=version, template_tags=FIXTURE_TAGS, tier=tier)
    entries.update(extra or {})
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('theme.json', json.dumps(manifest))
        for entry, data in entries.items():
            archive.writestr(entry, data)
    return buffer.getvalue()


def named_file(data, name=EVIL_NAME):
    handle = io.BytesIO(data)
    handle.name = name
    return handle


def store_user(username, *perms, superuser=False, staff=True, active=True):
    user = get_user_model().objects.create_user(username=username, email=f'{username}@example.test', password=None)
    user.is_staff, user.is_superuser, user.is_active = staff, superuser, active
    user.save()
    for perm in perms:
        app_label, codename = perm.split('.')
        user.user_permissions.add(Permission.objects.get(codename=codename, content_type__app_label=app_label))
    return get_user_model().objects.get(pk=user.pk)


def fake_user(pk, *perms, staff=True, superuser=False, active=True):
    """A user of a store whose schema the test does not build: the services read flags and has_perm only."""
    return SimpleNamespace(pk=pk, is_authenticated=True, is_active=active, is_staff=staff, is_superuser=superuser,
                           has_perm=lambda perm: (superuser and active) or perm in perms)


def set_entitlement(tenant, key, value):
    """Override one feature (bool) or limit (int; None = unlimited) for one store."""
    from apps.subscriptions.models import Entitlement, TenantEntitlementOverride
    defaults = {'note': 'ACME-TEST'}
    if isinstance(value, bool):
        defaults.update(enabled=value, limit=0, unlimited=False)
    else:
        defaults.update(enabled=True, limit=value or 0, unlimited=value is None)
    TenantEntitlementOverride.objects.update_or_create(
        tenant=tenant, entitlement=Entitlement.objects.get(key=key), defaults=defaults)
    cache.clear()


def enable_store(tenant, **limits):
    set_entitlement(tenant, FEATURE, True)
    for key in (LIMIT_THEMES_MAX, LIMIT_VERSIONS_KEPT, LIMIT_MAX_BYTES, LIMIT_UPLOADS_PER_HOUR):
        set_entitlement(tenant, key, limits.get(key))


@contextmanager
def as_store(tenant):
    previous = connection.tenant
    connection.set_tenant(tenant)
    try:
        yield
    finally:
        connection.set_tenant(previous)


class StoreServiceTestCase(ThemeTestMixin, TenantTestCase):
    @classmethod
    def setUpClass(cls):
        cls._quarantine_dir = tempfile.mkdtemp(prefix='acme-test-quarantine-')
        cls._quarantine_settings = override_settings(THEME_QUARANTINE='file://' + cls._quarantine_dir)
        cls._quarantine_settings.enable()
        try:
            super().setUpClass()
        except BaseException:
            cls._quarantine_settings.disable()
            raise
        other = Tenant(schema_name='acme_test_store_b', name='ACME-TEST Store B',
                       paid_until=datetime.date(2099, 1, 1), on_trial=False)
        other.auto_create_schema = False
        with schema_context('public'):
            other.save()
        cls.other = other

    @classmethod
    def tearDownClass(cls):
        with schema_context('public'):
            TenantThemePin.objects.filter(tenant=cls.other).delete()
            ThemeUploadJob.objects.filter(tenant=cls.other).delete()
            ThemeVersion.objects.filter(theme__owner_tenant=cls.other).delete()
            Theme.objects.filter(owner_tenant=cls.other).delete()
            Tenant.objects.filter(pk=cls.other.pk).delete()
        super().tearDownClass()
        cls._quarantine_settings.disable()
        shutil.rmtree(cls._quarantine_dir, ignore_errors=True)

    def setUp(self):
        enable_store(self.tenant)
        self.uploader = store_user('acme-test-uploader', PERM_UPLOAD)
        self.publisher = store_user('acme-test-publisher', PERM_PUBLISH)

    def upload(self, data=None, user=None):
        data = store_zip() if data is None else data
        with mock.patch(DELAY) as delay, self.captureOnCommitCallbacks(execute=True):
            job = store_services.start_upload(named_file(data), len(data), user=user or self.uploader)
        delay.assert_called_once_with(str(job.pk))
        return job

    def process(self, job, scan=CLEAN):
        side_effect = scan if isinstance(scan, Exception) else None
        with mock.patch(SCAN, return_value=scan, side_effect=side_effect):
            store_services.process_upload(str(job.pk))
        job.refresh_from_db()
        return job

    def upload_and_process(self, version='1.0.0', name='acme-test-store-theme', **kwargs):
        return self.process(self.upload(store_zip(version=version, name=name, **kwargs)))

    def version_of(self, job):
        return ThemeVersion.objects.for_store(self.tenant).get(theme=job.theme)

    def version_of_number(self, job, number):
        return ThemeVersion.objects.for_store(self.tenant).get(theme=job.theme, version=number)

    def assert_failed(self, job, rule):
        self.assertEqual(job.status, ThemeUploadJob.STATUS_FAILED)
        self.assertIn(rule, [error['rule'] for error in job.errors])
        for error in job.errors:
            self.assertEqual(set(error), {'path', 'line', 'rule', 'message'})
            self.assertNotIn('Traceback', error['message'])


class HappyPathTests(StoreServiceTestCase):
    def test_upload_process_submit_approve_pin(self):
        job = self.upload()
        self.assertEqual(job.status, ThemeUploadJob.STATUS_QUEUED)
        self.assertEqual(job.tenant_id, self.tenant.pk)
        self.assertEqual(job.uploaded_by_id, self.uploader.pk)
        key = job.quarantine_key
        self.assertTrue(key.startswith(f'{self.tenant.pk}/'))

        job = self.process(job)
        self.assertEqual(job.status, ThemeUploadJob.STATUS_SUCCEEDED, job.errors)
        self.assertEqual(job.errors, [])
        self.assertIsNotNone(job.finished_at)
        version = self.version_of(job)
        self.assertEqual(version.theme.name, store_theme_name(self.tenant, 'acme-test-store-theme'))
        self.assertEqual((version.theme.tier, version.theme.owner_tenant_id), (Theme.TIER_STORE, self.tenant.pk))
        self.assertEqual((version.version, version.status), ('1.0.0', ThemeVersion.STATUS_INSTALLED))
        self.assertEqual(version.uploaded_by_id, self.uploader.pk)
        self.assertEqual(version.key_id, 'acme-test-key-store')
        self.assertEqual(version.manifest['name'], version.theme.name)
        self.assertEqual(version.manifest['tier'], 'store')
        self.assertEqual(version.review_report['scan'], {'clean': True, 'signature': None})
        self.assertIn('templates/layout/acme-test-base.html', version.review_report['added'])
        # A first upload has no approved base: every file shows as added.
        self.assertIsNone(version.review_report['previous_version'])
        self.assertEqual((version.review_report['changed'], version.review_report['removed']), ([], []))
        self.assertEqual(len(version.review_report['added']),
                         len([p for p in FIXTURE.rglob('*') if p.is_file() and p.name != 'theme.json']))
        with self.assertRaises(Exception):
            get_quarantine().get(key)  # deleted on success

        store_services.submit(version, user=self.uploader)
        version.refresh_from_db()
        self.assertEqual(version.status, ThemeVersion.STATUS_SUBMITTED)
        self.assertIsNotNone(version.submitted_at)
        with schema_context('public'):
            self.assertEqual(list(store_services.review_queue(user=platform_superuser())), [version])
            store_services.approve_store(version, user=platform_superuser())
        version.refresh_from_db()
        self.assertEqual(version.status, ThemeVersion.STATUS_APPROVED)
        self.assertEqual(version.reviewed_by_id, platform_superuser().pk)
        self.assertIsNotNone(version.approved_at)
        self.assertEqual(list(TenantThemeAllowance.objects.filter(theme=version.theme).values_list(
            'tenant_id', flat=True)), [self.tenant.pk])
        with schema_context('public'), self.assertRaises(NotAllowed), self.assertLogs('primzel.audit'):
            services.allow(self.other, version.theme, user=platform_superuser())

        pin = services.pin(version, user=self.publisher, lock_version=None)
        self.assertEqual(pin.version_id, version.pk)

    def approve(self, version):
        store_services.submit(version, user=self.uploader)
        with schema_context('public'):
            store_services.approve_store(version, user=platform_superuser())
        version.refresh_from_db()
        return version

    def test_second_upload_reuses_theme_and_diffs_against_approved(self):
        first = self.upload_and_process('1.0.0')
        self.approve(self.version_of(first))
        changed = store_zip('1.1.0', extra={'static/css/acme-test.css': b'.acme-test { color: red; }\n'})
        second = self.process(self.upload(changed))
        self.assertEqual(second.status, ThemeUploadJob.STATUS_SUCCEEDED, second.errors)
        self.assertEqual(first.theme_id, second.theme_id)
        new = ThemeVersion.objects.for_store(self.tenant).get(theme=second.theme, version='1.1.0')
        self.assertEqual(new.review_report['changed'], ['static/css/acme-test.css'])
        self.assertEqual(new.review_report['previous_version'], '1.0.0')

    def test_diff_base_is_newest_approved_not_newest_upload(self):
        self.approve(self.version_of(self.upload_and_process('1.0.0')))
        hidden = {'static/css/acme-test.css': b'.acme-test-hidden { color: red; }\n'}
        self.upload_and_process('1.1.0', extra=hidden)  # never submitted
        tweak = {**hidden, 'static/js/acme-test.js': b'console.log("ACME-TEST tweak");\n'}
        job = self.upload_and_process('1.2.0', extra=tweak)
        latest = self.version_of_number(job, '1.2.0')
        self.assertEqual(latest.review_report['previous_version'], '1.0.0')
        store_services.submit(latest, user=self.uploader)
        latest.refresh_from_db()
        self.assertEqual(latest.review_report['previous_version'], '1.0.0')
        self.assertEqual(latest.review_report['changed'], ['static/css/acme-test.css', 'static/js/acme-test.js'])
        self.assertTrue(any('acme-test-hidden' in line
                            for line in latest.review_report['diffs']['static/css/acme-test.css']))

    def test_submit_rebases_report_on_current_approved(self):
        first = self.version_of(self.upload_and_process('1.0.0'))
        store_services.submit(first, user=self.uploader)
        changed = {'static/css/acme-test.css': b'.acme-test { color: blue; }\n'}
        second = self.version_of_number(self.upload_and_process('1.1.0', extra=changed), '1.1.0')
        self.assertIsNone(second.review_report['previous_version'])  # nothing approved at upload time
        with schema_context('public'):
            store_services.approve_store(first, user=platform_superuser())
        store_services.submit(second, user=self.uploader)
        second.refresh_from_db()
        self.assertEqual(second.review_report['previous_version'], '1.0.0')
        self.assertEqual(second.review_report['changed'], ['static/css/acme-test.css'])
        self.assertEqual(second.review_report['added'], [])
        self.assertEqual(second.review_report['scan'], {'clean': True, 'signature': None})

    def test_approve_refused_when_owner_lost_feature(self):
        version = self.version_of(self.upload_and_process())
        store_services.submit(version, user=self.uploader)
        set_entitlement(self.tenant, FEATURE, False)
        with schema_context('public'), self.assertRaises(NotAllowed), self.assertLogs('primzel.audit') as logs:
            store_services.approve_store(version, user=platform_superuser())
        self.assertIn('result=denied', logs.output[-1])
        version.refresh_from_db()
        self.assertEqual(version.status, ThemeVersion.STATUS_SUBMITTED)
        self.assertFalse(TenantThemeAllowance.objects.filter(theme=version.theme).exists())

    def test_reject_requires_note(self):
        version = self.version_of(self.upload_and_process())
        store_services.submit(version, user=self.uploader)
        with schema_context('public'):
            for note in ('', '   ', None):
                with self.subTest(note=note), self.assertRaises(NotAllowed):
                    store_services.reject(version, note, user=platform_superuser())
            store_services.reject(version, '  ACME-TEST please fix the footer.  ', user=platform_superuser())
        version.refresh_from_db()
        self.assertEqual(version.status, ThemeVersion.STATUS_REJECTED)
        self.assertEqual(version.review_note, 'ACME-TEST please fix the footer.')
        self.assertFalse(TenantThemeAllowance.objects.filter(theme=version.theme).exists())

    def test_approve_and_reject_need_submitted(self):
        version = self.version_of(self.upload_and_process())
        with schema_context('public'):
            with self.assertRaises(NotAllowed), self.assertLogs('primzel.audit'):
                store_services.approve_store(version, user=platform_superuser())
            with self.assertRaises(NotAllowed), self.assertLogs('primzel.audit'):
                store_services.reject(version, 'ACME-TEST', user=platform_superuser())

    def test_submit_needs_installed(self):
        version = self.version_of(self.upload_and_process())
        store_services.submit(version, user=self.uploader)
        with self.assertRaises(NotAllowed), self.assertLogs('primzel.audit') as logs:
            store_services.submit(version, user=self.uploader)
        self.assertIn('result=denied', logs.output[-1])

    def test_listings_are_scoped(self):
        job = self.upload_and_process()
        version = self.version_of(job)
        for user in (self.uploader, self.publisher):
            with self.subTest(user=user.username):
                self.assertEqual(list(store_services.store_jobs(user=user)), [job])
                self.assertEqual([v.pk for v in store_services.store_versions(user=user)], [version.pk])
        with self.assertLogs('primzel.audit') as logs:
            self.assertEqual(store_services.get_store_version(version.pk, user=self.publisher), version)
        self.assertIn('action=view', logs.output[-1])
        self.assertIn(f'target_id={version.pk}', logs.output[-1])
        self.assertIn('result=ok', logs.output[-1])
        from apps.subscriptions.testing import put_on_unlimited_tier
        put_on_unlimited_tier(self.other)
        enable_store(self.other)
        with as_store(self.other):
            b_staff = fake_user(880002, PERM_UPLOAD)
            self.assertEqual(list(store_services.store_jobs(user=b_staff)), [])
            self.assertEqual(list(store_services.store_versions(user=b_staff)), [])

    def test_listings_and_lookup_need_a_permission_and_the_feature(self):
        version = self.version_of(self.upload_and_process())
        nobody = store_user('acme-test-nobody')
        calls = (lambda user: store_services.store_jobs(user=user),
                 lambda user: store_services.store_versions(user=user),
                 lambda user: store_services.get_store_version(version.pk, user=user))
        for call in calls:
            for user in (nobody, None):
                with self.assertRaises(PermissionDenied), self.assertLogs('primzel.audit') as logs:
                    call(user)
                self.assertIn('result=denied', logs.output[-1])
        set_entitlement(self.tenant, FEATURE, False)
        for call in calls:
            with self.assertRaises(PermissionDenied), self.assertLogs('primzel.audit'):
                call(self.uploader)
        with schema_context('public'):
            for call in calls:
                with self.assertRaises(PermissionDenied), self.assertLogs('primzel.audit'):
                    call(platform_superuser())


class FailureTests(StoreServiceTestCase):
    def assert_no_version(self):
        self.assertFalse(ThemeVersion.objects.for_store(self.tenant).exists())

    def test_lint_error(self):
        bad = store_zip(extra={'templates/acme-test-bad.html': b'<p>ACME-TEST</p>\n<script>alert(1)</script>\n'})
        job = self.process(self.upload(bad))
        self.assert_failed(job, 'inline-script')
        error = next(e for e in job.errors if e['rule'] == 'inline-script')
        self.assertEqual((error['path'], error['line']), ('templates/acme-test-bad.html', 2))
        self.assert_no_version()

    def test_package_invalid(self):
        bad = store_zip(extra={'acme-test.exe': b'ACME-TEST'})
        job = self.process(self.upload(bad))
        self.assert_failed(job, 'package-invalid')
        self.assertIsNone(job.errors[0]['path'])
        self.assert_no_version()

    def test_non_utf8_template_reports_path(self):
        job = self.process(self.upload(store_zip(extra={'templates/acme-test-bin.html': b'\xff\xfe ACME-TEST'})))
        self.assert_failed(job, 'package-invalid')
        self.assertEqual(job.errors[0]['path'], 'templates/acme-test-bin.html')
        self.assertNotIn('acme-test-bin', job.errors[0]['message'])
        self.assert_no_version()

    def test_job_deleted_between_claim_and_commit(self):
        job = self.upload()
        real_commit = store_services._commit

        def delete_then_commit(job_pk, tenant, prepared):
            ThemeUploadJob.objects.filter(pk=job_pk).delete()
            return real_commit(job_pk, tenant, prepared)

        with mock.patch(SCAN, return_value=CLEAN), \
                mock.patch('apps.themes.store_services._commit', side_effect=delete_then_commit), \
                self.assertLogs('apps.themes.store_services', 'WARNING'):
            store_services.process_upload(str(job.pk))
        self.assert_no_version()

    def test_fail_tolerates_missing_job(self):
        job = self.upload()
        ThemeUploadJob.objects.filter(pk=job.pk).delete()
        with self.assertLogs('apps.themes.store_services', 'WARNING'):
            store_services._fail(job, self.tenant, [{'path': None, 'line': None, 'rule': 'x', 'message': 'y'}])

    def test_failure_after_store_put_removes_the_package(self):
        from apps.themes.store import get_store
        job = self.upload()
        # The last step after ThemeStore.put() is warming the cache (assets are published only on approval).
        broken = mock.Mock(ensure=mock.Mock(side_effect=RuntimeError('ACME-TEST')))
        with mock.patch('apps.themes.store_services.get_cache', return_value=broken), \
                self.assertLogs('apps.themes.store_services', 'ERROR'):
            job = self.process(job)
        self.assert_failed(job, 'internal-error')
        name = store_theme_name(self.tenant, 'acme-test-store-theme')
        self.assertFalse(get_store().exists(name, '1.0.0'))
        self.assert_no_version()

    def test_orphan_package_with_other_bytes_is_overwritten(self):
        from apps.themes.store import get_store
        name = store_theme_name(self.tenant, 'acme-test-store-theme')
        get_store().delete(name, '7.0.0')  # the test store outlives each test's rolled-back rows
        from apps.themes.store_signing import sign_store_package
        get_store().put(name, '7.0.0', b'ACME-TEST orphan', sign_store_package(b'ACME-TEST orphan'))
        job = self.upload_and_process('7.0.0')
        self.assertEqual(job.status, ThemeUploadJob.STATUS_SUCCEEDED, job.errors)
        self.assertNotEqual(get_store().get(name, '7.0.0')[0], b'ACME-TEST orphan')

    def test_existing_non_store_package_under_store_name_is_never_touched(self):
        from apps.themes.package import digest
        from apps.themes.signing import sign
        from apps.themes.store import get_store
        from apps.themes.testing import PLATFORM_KEY_ID
        name = store_theme_name(self.tenant, 'acme-test-store-theme')
        platform_sig = sign(self._theme_keys[PLATFORM_KEY_ID], PLATFORM_KEY_ID, digest(b'ACME-TEST platform'))
        for label, signature in (('platform-signed', platform_sig), ('unsigned', b'ACME-TEST not a signature')):
            with self.subTest(existing=label):
                get_store().delete(name, '7.1.0')
                get_store().put(name, '7.1.0', b'ACME-TEST platform', signature)
                job = self.upload_and_process('7.1.0')
                self.assert_failed(job, 'name-taken')
                self.assertEqual(get_store().get(name, '7.1.0'), (b'ACME-TEST platform', signature))
                self.assert_no_version()

    def test_wrong_tier_is_a_lint_error(self):
        job = self.process(self.upload(store_zip(tier='platform')))
        self.assert_failed(job, 'manifest-tier')
        self.assert_no_version()

    def test_malware(self):
        job = self.upload()
        with self.assertLogs('primzel.audit') as logs:
            job = self.process(job, scan=INFECTED)
        self.assert_failed(job, 'malware')
        self.assertIn('ACME-TEST-Signature', job.errors[0]['message'])
        self.assertTrue(any('action=scan' in line and 'result=infected' in line for line in logs.output))
        self.assert_no_version()
        self.assertTrue(get_quarantine().get(job.quarantine_key))  # kept for support

    def test_equal_or_lower_version(self):
        self.upload_and_process('1.0.0')
        for version in ('1.0.0', '0.9.0', '1.0.0-rc.1'):
            with self.subTest(version=version):
                job = self.upload_and_process(version)
                self.assert_failed(job, 'version-not-newer')
        self.assertEqual(ThemeVersion.objects.for_store(self.tenant).count(), 1)

    def test_theme_cap(self):
        set_entitlement(self.tenant, LIMIT_THEMES_MAX, 1)
        self.assertEqual(self.upload_and_process(name='acme-test-one').status, ThemeUploadJob.STATUS_SUCCEEDED)
        self.assertEqual(self.upload_and_process('2.0.0', name='acme-test-one').status,
                         ThemeUploadJob.STATUS_SUCCEEDED)  # a new version of an existing theme is not a new theme
        job = self.upload_and_process(name='acme-test-two')
        self.assert_failed(job, 'limit-reached')
        self.assertEqual(Theme.objects.for_store(self.tenant).count(), 1)

    def test_version_cap_with_nothing_to_archive(self):
        set_entitlement(self.tenant, LIMIT_VERSIONS_KEPT, 1)
        first = self.version_of(self.upload_and_process('1.0.0'))
        store_services.submit(first, user=self.uploader)
        job = self.upload_and_process('1.1.0')
        self.assert_failed(job, 'limit-reached')
        first.refresh_from_db()
        self.assertEqual(first.status, ThemeVersion.STATUS_SUBMITTED)
        self.assertEqual(ThemeVersion.objects.for_store(self.tenant).count(), 1)

    def test_version_cap_archives_oldest_unpinned(self):
        set_entitlement(self.tenant, LIMIT_VERSIONS_KEPT, 2)
        first = self.version_of(self.upload_and_process('1.0.0'))
        second = ThemeVersion.objects.for_store(self.tenant).get(
            version='1.1.0', theme=self.upload_and_process('1.1.0').theme)
        with self.assertLogs('primzel.audit') as logs:
            job = self.upload_and_process('1.2.0')
        self.assertEqual(job.status, ThemeUploadJob.STATUS_SUCCEEDED, job.errors)
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual(first.status, ThemeVersion.STATUS_ARCHIVED)
        self.assertEqual(second.status, ThemeVersion.STATUS_INSTALLED)
        self.assertTrue(any('action=archive' in line and 'version=1.0.0' in line for line in logs.output))
        # Archived versions still count for ordering.
        self.assert_failed(self.upload_and_process('1.0.1'), 'version-not-newer')

    def test_version_cap_skips_pinned(self):
        set_entitlement(self.tenant, LIMIT_VERSIONS_KEPT, 2)
        first = self.version_of(self.upload_and_process('1.0.0'))
        self.upload_and_process('1.1.0')
        # A pinned installed version can't happen through the services; guard against it anyway.
        TenantThemePin.objects.create(tenant=self.tenant, version=first)
        self.upload_and_process('1.2.0')
        first.refresh_from_db()
        self.assertEqual(first.status, ThemeVersion.STATUS_INSTALLED)
        self.assertEqual(ThemeVersion.objects.for_store(self.tenant).get(version='1.1.0').status,
                         ThemeVersion.STATUS_ARCHIVED)

    def test_scanner_unavailable_keeps_job_processing_then_retry_succeeds(self):
        job = self.upload()
        with mock.patch(SCAN, side_effect=ScannerUnavailable('ACME-TEST down')), \
                self.assertRaises(ScannerUnavailable), self.assertLogs('primzel.audit') as logs:
            store_services.process_upload(str(job.pk))
        job.refresh_from_db()
        self.assertEqual(job.status, ThemeUploadJob.STATUS_PROCESSING)
        self.assertTrue(any('action=scan' in line and 'result=error' in line for line in logs.output))
        self.assert_no_version()
        job = self.process(job)  # the Celery retry
        self.assertEqual(job.status, ThemeUploadJob.STATUS_SUCCEEDED, job.errors)

    def test_finished_job_is_not_processed_again(self):
        job = self.upload_and_process()
        with mock.patch(SCAN) as scan:
            store_services.process_upload(str(job.pk))
        scan.assert_not_called()
        self.assertEqual(ThemeVersion.objects.for_store(self.tenant).count(), 1)

    def test_unknown_job_is_ignored(self):
        store_services.process_upload('00000000-0000-0000-0000-000000000000')
        store_services.process_upload('ACME-TEST-not-a-uuid')

    def test_unexpected_error_is_internal_error_without_traceback(self):
        job = self.upload()
        with mock.patch('apps.themes.store_services.sign_store_package', side_effect=RuntimeError('ACME-TEST')), \
                self.assertLogs('apps.themes.store_services', 'ERROR') as logs:
            job = self.process(job)
        self.assert_failed(job, 'internal-error')
        self.assertNotIn('ACME-TEST', job.errors[0]['message'])
        errors = [r for r in logs.records if r.levelname == 'ERROR']
        self.assertEqual(len(errors), 1)
        self.assertIn(str(job.pk), errors[0].getMessage())
        self.assertIn('RuntimeError', errors[0].getMessage())
        self.assertNotIn('ACME-TEST', errors[0].getMessage())
        self.assertIsNone(errors[0].exc_info)
        self.assert_no_version()

    def test_feature_turned_off_before_processing(self):
        job = self.upload()
        set_entitlement(self.tenant, FEATURE, False)
        self.assert_failed(self.process(job), 'not-allowed')
        self.assert_no_version()


class UploadCheckTests(StoreServiceTestCase):
    def test_declared_size_over_limit(self):
        set_entitlement(self.tenant, LIMIT_MAX_BYTES, 100)
        data = store_zip()
        with self.assertRaises(UploadRejected), self.assertLogs('primzel.audit') as logs:
            store_services.start_upload(named_file(data), len(data), user=self.uploader)
        self.assertIn('result=rejected', logs.output[-1])
        self.assertFalse(ThemeUploadJob.objects.for_store(self.tenant).exists())

    def test_streamed_size_over_limit_despite_small_declared_size(self):
        data = store_zip()
        set_entitlement(self.tenant, LIMIT_MAX_BYTES, len(data) - 1)
        with self.assertRaises(UploadRejected), self.assertLogs('primzel.audit'):
            store_services.start_upload(named_file(data), 10, user=self.uploader)
        self.assertFalse(ThemeUploadJob.objects.for_store(self.tenant).exists())

    def test_size_capped_by_scanner_limit_when_unlimited(self):
        data = store_zip()
        with override_settings(THEME_CLAMD_STREAM_MAX_BYTES=len(data) - 1), self.assertRaises(UploadRejected), \
                self.assertLogs('primzel.audit'):
            store_services.start_upload(named_file(data), len(data), user=self.uploader)

    def test_zero_size_limit_refuses(self):
        set_entitlement(self.tenant, LIMIT_MAX_BYTES, 0)
        data = store_zip()
        with self.assertRaises(UploadRejected), self.assertLogs('primzel.audit'):
            store_services.start_upload(named_file(data), len(data), user=self.uploader)

    def test_magic_bytes(self):
        empty = io.BytesIO()
        zipfile.ZipFile(empty, 'w').close()
        for data in (b'ACME-TEST not a zip', b'', empty.getvalue(), b'PK'):
            with self.subTest(data=data[:4]), self.assertRaises(UploadRejected), self.assertLogs('primzel.audit'):
                store_services.start_upload(named_file(data), len(data), user=self.uploader)
        self.assertFalse(ThemeUploadJob.objects.for_store(self.tenant).exists())

    def test_upload_rate(self):
        set_entitlement(self.tenant, LIMIT_UPLOADS_PER_HOUR, 1)
        self.upload()
        data = store_zip()
        with self.assertRaises(LimitExceeded), self.assertLogs('primzel.audit') as logs:
            store_services.start_upload(named_file(data), len(data), user=self.uploader)
        self.assertIn('result=rejected', logs.output[-1])
        ThemeUploadJob.objects.for_store(self.tenant).update(
            created_at=datetime.datetime(2020, 1, 1, tzinfo=datetime.timezone.utc))
        self.upload()  # older jobs don't count

    def test_zero_upload_rate_refuses(self):
        set_entitlement(self.tenant, LIMIT_UPLOADS_PER_HOUR, 0)
        data = store_zip()
        with self.assertRaises(LimitExceeded), self.assertLogs('primzel.audit'):
            store_services.start_upload(named_file(data), len(data), user=self.uploader)


class IsolationTests(StoreServiceTestCase):
    def setUp(self):
        super().setUp()
        enable_store(self.other)
        self.a_version = self.version_of(self.upload_and_process())
        self.b_staff = fake_user(880001, PERM_UPLOAD, PERM_PUBLISH)

    def setup_other_subscription(self):
        from apps.subscriptions.testing import put_on_unlimited_tier
        put_on_unlimited_tier(self.other)
        enable_store(self.other)

    def assert_denied_with_target(self, logs, action):
        line = logs.output[-1]
        self.assertIn(f'action={action}', line)
        self.assertIn('result=denied', line)
        self.assertIn(f'target_id={self.a_version.pk}', line)
        self.assertIn('tenant_schema=acme_test_store_b', line)

    def test_submit_and_get_of_another_store_version_are_404(self):
        self.setup_other_subscription()
        with as_store(self.other):
            with self.assertRaises(Http404), self.assertLogs('primzel.audit') as logs:
                store_services.submit(self.a_version.pk, user=self.b_staff)
            self.assert_denied_with_target(logs, 'submit')
            with self.assertRaises(Http404), self.assertLogs('primzel.audit') as logs:
                store_services.submit(self.a_version, user=self.b_staff)
            self.assert_denied_with_target(logs, 'submit')
            with self.assertRaises(Http404), self.assertLogs('primzel.audit') as logs:
                store_services.get_store_version(self.a_version.pk, user=self.b_staff)
            self.assert_denied_with_target(logs, 'view')
        self.a_version.refresh_from_db()
        self.assertEqual(self.a_version.status, ThemeVersion.STATUS_INSTALLED)
        with self.assertLogs('primzel.audit'):
            self.assertEqual(store_services.get_store_version(self.a_version.pk, user=self.uploader), self.a_version)
        with self.assertRaises(Http404), self.assertLogs('primzel.audit') as logs:
            store_services.get_store_version('ACME-TEST-not-an-id', user=self.uploader)
        self.assertIn('target_id=invalid', logs.output[-1])

    def test_pin_of_another_store_version_is_not_allowed(self):
        self.setup_other_subscription()
        self.a_version.status = ThemeVersion.STATUS_APPROVED
        self.a_version.save()
        TenantThemeAllowance.objects.create(tenant=self.tenant, theme=self.a_version.theme)
        with as_store(self.other), self.assertRaises(NotAllowed), self.assertLogs('primzel.audit') as logs:
            services.pin(self.a_version, user=self.b_staff, lock_version=None)
        self.assertIn('action=pin', logs.output[-1])
        self.assertIn('result=denied', logs.output[-1])
        self.assertFalse(TenantThemePin.objects.filter(tenant=self.other).exists())

    def test_rollback_only_touches_own_pin(self):
        self.setup_other_subscription()
        platform = Theme.objects.create(name='acme-test-platform', display_name='ACME-TEST', tier='platform')
        platform_version = ThemeVersion.objects.create(theme=platform, version='1.0.0', manifest={}, sha256='0' * 64,
                                                       key_id='acme-test-key-platform', status='approved')
        TenantThemePin.objects.create(tenant=self.tenant, version=platform_version, previous_version=self.a_version)
        with as_store(self.other):
            with self.assertRaises(NotAllowed), self.assertLogs('primzel.audit') as logs:
                services.rollback(user=self.b_staff, lock_version=1)
            self.assertIn('result=denied', logs.output[-1])
            # Even a corrupted pin pointing at another store's version is refused.
            TenantThemeAllowance.objects.create(tenant=self.other, theme=platform)
            pin = TenantThemePin.objects.create(tenant=self.other, version=platform_version,
                                                previous_version=self.a_version)
            with self.assertRaises(NotAllowed), self.assertLogs('primzel.audit') as logs:
                services.rollback(user=self.b_staff, lock_version=1)
            self.assertIn('result=denied', logs.output[-1])
            pin.refresh_from_db()
            self.assertEqual(pin.version_id, platform_version.pk)
        self.assertEqual(TenantThemePin.objects.get(tenant=self.tenant).version_id, platform_version.pk)

    def test_job_with_another_tenants_quarantine_key_fails(self):
        data = store_zip()
        foreign_key = get_quarantine().put(self.other.pk, io.BytesIO(data), len(data) + 1)
        job = ThemeUploadJob.objects.create(tenant=self.tenant, uploaded_by_id=self.uploader.pk,
                                            quarantine_key=foreign_key)
        with mock.patch(SCAN, return_value=CLEAN) as scan:
            store_services.process_upload(str(job.pk))
        scan.assert_not_called()
        job.refresh_from_db()
        self.assert_failed(job, 'quarantine-tenant')
        self.assertEqual(ThemeVersion.objects.for_store(self.tenant).count(), 1)


class AuthorizationTests(StoreServiceTestCase):
    def attempt_upload(self, user):
        data = store_zip()
        with mock.patch(DELAY), self.captureOnCommitCallbacks(execute=True):
            return store_services.start_upload(named_file(data), len(data), user=user)

    def approved_version(self):
        version = self.version_of(self.upload_and_process())
        store_services.submit(version, user=self.uploader)
        with schema_context('public'):
            store_services.approve_store(version, user=platform_superuser())
        version.refresh_from_db()
        return version

    def assert_denied(self, call, exception=PermissionDenied):
        with self.assertRaises(exception), self.assertLogs('primzel.audit') as logs:
            call()
        self.assertIn('result=denied', logs.output[-1])

    def test_matrix(self):
        version = self.approved_version()
        nobody = store_user('acme-test-nobody')
        upload_only = self.uploader
        publish_only = self.publisher
        both = store_user('acme-test-both', PERM_UPLOAD, PERM_PUBLISH)
        superuser = store_user('acme-test-super', superuser=True)
        not_staff = store_user('acme-test-notstaff', PERM_UPLOAD, PERM_PUBLISH, staff=False)
        inactive = store_user('acme-test-inactive', PERM_UPLOAD, PERM_PUBLISH, active=False)

        for user in (nobody, publish_only, not_staff, inactive, None):
            with self.subTest(upload=getattr(user, 'username', None)):
                self.assert_denied(lambda: self.attempt_upload(user))
                self.assert_denied(lambda: store_services.submit(version, user=user))
        for user in (upload_only, both, superuser):
            with self.subTest(upload=user.username):
                self.attempt_upload(user)

        for user in (nobody, upload_only, not_staff, inactive):
            with self.subTest(pin=user.username):
                self.assert_denied(lambda: services.pin(version, user=user, lock_version=None))
        lock = None
        for user in (publish_only, both, superuser):
            with self.subTest(pin=user.username):
                lock = services.pin(version, user=user, lock_version=lock).lock_version
        newer = self.version_of_number(self.upload_and_process('1.1.0'), '1.1.0')
        store_services.submit(newer, user=self.uploader)
        with schema_context('public'):
            store_services.approve_store(newer, user=platform_superuser())
        newer.refresh_from_db()
        lock = services.pin(newer, user=publish_only, lock_version=lock).lock_version
        for user in (nobody, upload_only, not_staff, inactive):
            with self.subTest(rollback=user.username):
                self.assert_denied(lambda: services.rollback(user=user, lock_version=lock))
        self.assertEqual(services.rollback(user=publish_only, lock_version=lock).version_id, version.pk)

    def test_feature_off(self):
        set_entitlement(self.tenant, FEATURE, False)
        self.assert_denied(lambda: self.attempt_upload(self.uploader))
        self.assert_denied(lambda: self.attempt_upload(store_user('acme-test-super', superuser=True)))

    def test_feature_off_blocks_store_pin(self):
        version = self.approved_version()
        set_entitlement(self.tenant, FEATURE, False)
        self.assert_denied(lambda: services.pin(version, user=self.publisher, lock_version=None))

    def test_public_schema(self):
        with schema_context('public'):
            self.assert_denied(lambda: self.attempt_upload(platform_superuser()))
            self.assert_denied(lambda: store_services.submit(1, user=platform_superuser()))

    def test_store_superuser_cannot_review(self):
        version = self.version_of(self.upload_and_process())
        store_services.submit(version, user=self.uploader)
        superuser = store_user('acme-test-super', superuser=True)
        self.assert_denied(lambda: store_services.approve_store(version, user=superuser))
        self.assert_denied(lambda: store_services.reject(version, 'ACME-TEST', user=superuser))
        self.assert_denied(lambda: store_services.review_queue(user=superuser))
        self.assert_denied(lambda: store_services.approve_store(version, user=platform_superuser()))

    def test_public_reviewer_permission(self):
        version = self.version_of(self.upload_and_process())
        store_services.submit(version, user=self.uploader)
        staff = fake_user(770001)
        inactive = fake_user(770002, 'themes.review_store_theme', active=False)
        reviewer = fake_user(770003, 'themes.review_store_theme')
        with schema_context('public'):
            for user in (staff, inactive, None):
                with self.subTest(user=getattr(user, 'pk', None)):
                    self.assert_denied(lambda: store_services.approve_store(version, user=user))
            store_services.approve_store(version, user=reviewer)
        version.refresh_from_db()
        self.assertEqual((version.status, version.reviewed_by_id), (ThemeVersion.STATUS_APPROVED, 770003))

    def test_platform_versions_keep_existing_pin_rules(self):
        platform = Theme.objects.create(name='acme-test-platform', display_name='ACME-TEST', tier='platform')
        version = ThemeVersion.objects.create(theme=platform, version='1.0.0', manifest={}, sha256='0' * 64,
                                              key_id='acme-test-key-platform', status='approved')
        TenantThemeAllowance.objects.create(tenant=self.tenant, theme=platform)
        plain_staff = store_user('acme-test-plain')
        # No store permission is needed: it gets as far as the cache (this fake version is not in the store).
        with self.assertRaises(Exception) as raised, self.assertLogs('primzel.audit'):
            services.pin(version, user=plain_staff, lock_version=None)
        self.assertNotIsInstance(raised.exception, (PermissionDenied, NotAllowed))


class AuditContentTests(StoreServiceTestCase):
    def test_audit_lines_have_ids_and_names_only(self):
        data = store_zip()
        with self.assertLogs('primzel.audit') as logs:
            with mock.patch(DELAY), self.captureOnCommitCallbacks(execute=True):
                job = store_services.start_upload(named_file(data, EVIL_NAME), len(data), user=self.uploader)
            job = self.process(job)
            version = self.version_of(job)
            store_services.submit(version, user=self.uploader)
            with schema_context('public'):
                store_services.approve_store(version, user=platform_superuser())
        text = '\n'.join(logs.output)
        for forbidden in ('evil', '<script>', EVIL_NAME, 'PK', 'acme-test-base', 'ACME-TEST Store Theme',
                          job.quarantine_key.split('/')[1]):
            self.assertNotIn(forbidden, text)
        for line in logs.output:
            self.assertIn('themes_audit action=', line)
            self.assertIn('tenant_schema=', line)
        actions = [line.split('action=')[1].split()[0] for line in logs.output]
        for action in ('upload', 'scan', 'process', 'submit', 'approve'):
            self.assertIn(action, actions)
        self.assertIn(f'theme={version.theme.name} version=1.0.0', text)
        self.assertNotIn(EVIL_NAME, json.dumps(job.errors))

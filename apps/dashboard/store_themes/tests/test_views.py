"""The store "My themes" dashboard (AC-3, AC-6). All data is obviously fake (ACME-TEST).

Store B has no schema in these tests (only store A's is built), so isolation is covered two ways: store A's staff, over
real HTTP, ask for rows that belong to store B; and store B's staff (a stand-in user, with connection.tenant set to
store B, as the services tests do) call the views directly for store A's ids. Both must be 404.
"""
import json
import shutil
import tempfile
import uuid
from pathlib import Path
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.http import Http404
from django.test import RequestFactory, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django_tenants.test.client import TenantClient
from django_tenants.utils import schema_context

from apps.dashboard.store_themes import views
from apps.dashboard.store_themes.constants import FEATURE, LIMIT_MAX_BYTES, PERM_PUBLISH, PERM_UPLOAD
from apps.themes import services, store_services
from apps.themes.models import TenantThemePin, Theme, ThemeUploadJob, ThemeVersion
from apps.themes.testing import platform_superuser
from apps.themes.tests import test_store_services as sst

STORAGES = {
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
}
MARKER = 'ACME-TEST-SOURCE-MARKER-7f3a'
MARKER_FILE = {'templates/partials/acme-test-marker.html': f'<p class="{MARKER}">{{{{ item.title }}}}</p>'.encode()}
MB = 1024 * 1024


def page_url():
    return reverse('dashboard:store_themes:my_themes')


def detail_url(pk):
    return reverse('dashboard:store_themes:version_detail', args=[pk])


def action_url(pk, action):
    return reverse('dashboard:store_themes:version_action', args=[pk, action])


def job_url(job_id):
    return reverse('dashboard:store_themes:job_status', args=[job_id])


def real_queries(context):
    return [q['sql'] for q in context.captured_queries if not q['sql'].startswith('SET search_path')]


def files_under(folder):
    return [p for p in Path(folder).rglob('*') if p.is_file()]


class ViewTestCase(sst.StoreServiceTestCase):
    def setUp(self):
        super().setUp()
        storages = override_settings(STORAGES=STORAGES)
        storages.enable()
        self.addCleanup(storages.disable)
        self.nobody = sst.store_user('acme-test-nobody')
        self.both = sst.store_user('acme-test-both', PERM_UPLOAD, PERM_PUBLISH)
        self.client = TenantClient(self.tenant)

    def login(self, user):
        self.client.force_login(user)

    def approved_version(self, **kwargs):
        version = self.version_of(self.upload_and_process(**kwargs))
        store_services.submit(version, user=self.uploader)
        with schema_context('public'):
            store_services.approve_store(version, user=platform_superuser())
        version.refresh_from_db()
        return version

    def fresh_quarantine(self):
        folder = tempfile.mkdtemp(prefix='acme-test-quarantine-view-')
        self.addCleanup(shutil.rmtree, folder, True)
        setting = override_settings(THEME_QUARANTINE='file://' + folder)
        setting.enable()
        self.addCleanup(setting.disable)
        return folder

    def post_upload(self, data, client=None, **extra):
        upload = SimpleUploadedFile('acme-test-theme.zip', data, content_type='application/zip')
        with mock.patch(sst.DELAY), self.captureOnCommitCallbacks(execute=True):
            return (client or self.client).post(page_url(), {'package': upload}, **extra)


class PermissionMatrixTests(ViewTestCase):
    def setUp(self):
        super().setUp()
        self.installed = self.version_of(self.upload_and_process(name='acme-test-installed'))
        self.approved = self.approved_version(name='acme-test-approved')

    def test_read_pages(self):
        cases = ((self.nobody, 403), (self.uploader, 200), (self.publisher, 200), (self.both, 200))
        for user, expected in cases:
            with self.subTest(user=user.username):
                self.login(user)
                self.assertEqual(self.client.get(page_url()).status_code, expected)
                self.assertEqual(self.client.get(detail_url(self.installed.pk)).status_code, expected)
                job = ThemeUploadJob.objects.for_store(self.tenant).first()
                self.assertEqual(self.client.get(job_url(job.pk)).status_code, expected)

    def test_buttons_follow_permissions(self):
        submit = action_url(self.installed.pk, 'submit')
        make_live = action_url(self.approved.pk, 'make_live')
        preview = action_url(self.installed.pk, 'preview')
        cases = ((self.uploader, True, False), (self.publisher, False, True), (self.both, True, True))
        for user, can_upload, can_publish in cases:
            with self.subTest(user=user.username):
                self.login(user)
                content = self.client.get(page_url()).content.decode()
                self.assertEqual('name="package"' in content, can_upload)
                self.assertEqual(submit in content, can_upload)
                self.assertEqual(make_live in content, can_publish)
                self.assertIn(preview, content)

    def test_actions_need_the_right_permission(self):
        cases = (
            (self.publisher, self.installed, 'submit'),
            (self.uploader, self.approved, 'make_live'),
            (self.uploader, self.approved, 'rollback'),
            (self.nobody, self.installed, 'preview'),
        )
        for user, version, action in cases:
            with self.subTest(user=user.username, action=action):
                self.login(user)
                response = self.client.post(action_url(version.pk, action), {'lock_version': ''})
                self.assertEqual(response.status_code, 403)
        self.installed.refresh_from_db()
        self.assertEqual(self.installed.status, ThemeVersion.STATUS_INSTALLED)
        self.assertFalse(TenantThemePin.objects.filter(tenant=self.tenant).exists())

    def test_upload_needs_upload_permission(self):
        for user in (self.nobody, self.publisher):
            with self.subTest(user=user.username):
                self.login(user)
                self.assertEqual(self.post_upload(sst.store_zip()).status_code, 403)
        self.assertEqual(ThemeUploadJob.objects.for_store(self.tenant).count(), 2)  # the two from setUp

    def test_allowed_actions(self):
        self.login(self.both)
        response = self.client.post(action_url(self.installed.pk, 'submit'))
        self.assertRedirects(response, detail_url(self.installed.pk), fetch_redirect_response=False)
        self.installed.refresh_from_db()
        self.assertEqual(self.installed.status, ThemeVersion.STATUS_SUBMITTED)

        response = self.client.post(action_url(self.approved.pk, 'make_live'), {'lock_version': ''})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(TenantThemePin.objects.get(tenant=self.tenant).version_id, self.approved.pk)

        response = self.client.post(action_url(self.installed.pk, 'preview'))
        self.assertRedirects(response, '/', fetch_redirect_response=False)
        self.assertEqual(self.client.session[services.PREVIEW_SESSION_KEY], self.installed.pk)

    def test_upload_is_202_for_ajax_and_redirect_otherwise(self):
        self.login(self.uploader)
        response = self.post_upload(sst.store_zip(name='acme-test-ajax'), HTTP_ACCEPT='application/json')
        self.assertEqual(response.status_code, 202)
        job = ThemeUploadJob.objects.for_store(self.tenant).get(pk=response.json()['job_id'])
        self.assertEqual(job.status, ThemeUploadJob.STATUS_QUEUED)
        self.assertEqual(set(response.json()), {'job_id'})
        response = self.post_upload(sst.store_zip(name='acme-test-plain'))
        self.assertRedirects(response, page_url(), fetch_redirect_response=False)

    def test_service_errors_are_400_json(self):
        self.login(self.uploader)
        response = self.post_upload(b'ACME-TEST not a zip', HTTP_ACCEPT='application/json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('not a zip', response.json()['error'])
        response = self.client.post(action_url(self.approved.pk, 'submit'), HTTP_ACCEPT='application/json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('error', response.json())

    def test_unknown_action_is_404(self):
        self.login(self.both)
        self.assertEqual(self.client.post(action_url(self.installed.pk, 'delete')).status_code, 404)

    def test_get_on_action_is_not_allowed(self):
        self.login(self.both)
        self.assertEqual(self.client.get(action_url(self.installed.pk, 'submit')).status_code, 405)

    def test_feature_off_renders_the_upsell(self):
        sst.set_entitlement(self.tenant, FEATURE, False)
        self.login(self.both)
        for url in (page_url(), detail_url(self.installed.pk)):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertTemplateUsed(response, 'subscriptions/upgrade.html')
        response = self.client.post(action_url(self.installed.pk, 'submit'))
        self.assertTemplateUsed(response, 'subscriptions/upgrade.html')
        self.installed.refresh_from_db()
        self.assertEqual(self.installed.status, ThemeVersion.STATUS_INSTALLED)

    def test_job_status_feature_off_is_403_json_for_json_clients(self):
        job = ThemeUploadJob.objects.for_store(self.tenant).first()
        sst.set_entitlement(self.tenant, FEATURE, False)
        self.login(self.both)
        response = self.client.get(job_url(job.pk), HTTP_ACCEPT='application/json')
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json(), {'error': 'feature_unavailable'})
        # The same check in the view itself (without TierMiddleware in front) answers JSON too.
        request = RequestFactory().get(job_url(job.pk), HTTP_ACCEPT='application/json')
        request.user = self.both
        request.tenant = self.tenant
        response = views.JobStatusView.as_view()(request, job_id=job.pk)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(json.loads(response.content), {'error': 'feature_unavailable'})

    def test_feature_check_in_the_view_itself(self):
        """Even without TierMiddleware in front, the view refuses (FeatureDisabled renders the upsell)."""
        from apps.subscriptions.guards import FeatureDisabled
        sst.set_entitlement(self.tenant, FEATURE, False)
        request = RequestFactory().get(page_url())
        request.user = self.both
        request.tenant = self.tenant
        with self.assertRaises(FeatureDisabled):
            views.MyThemesView.as_view()(request)

    def test_non_staff_is_denied(self):
        customer = sst.store_user('acme-test-customer', PERM_UPLOAD, PERM_PUBLISH, staff=False)
        self.login(customer)
        self.assertIn(self.client.get(page_url()).status_code, (302, 403))


class FormTargetTests(ViewTestCase):
    def test_upload_form_and_page_links_point_at_the_page(self):
        for index in range(21):
            ThemeVersion.objects.create(
                theme=Theme.objects.get_or_create(name=f's{self.tenant.pk}-acme-test-page', tier=Theme.TIER_STORE,
                                                  owner_tenant=self.tenant,
                                                  defaults={'display_name': 'ACME-TEST Page'})[0],
                version=f'1.0.{index}', manifest={}, sha256='0' * 64, key_id='acme-test-key-store')
        self.login(self.uploader)
        content = self.client.get(page_url()).content.decode()
        self.assertIn(f'<form method="post" action="{page_url()}" enctype="multipart/form-data">', content)
        self.assertIn(f'href="{page_url()}?page=2"', content)
        self.assertNotIn('href="?page=', content)


class ChooserTabTests(ViewTestCase):
    def test_link_shown_only_with_permission_and_feature(self):
        chooser = reverse('dashboard:themes:chooser')
        for user, shown in ((self.nobody, False), (self.uploader, True), (self.publisher, True)):
            with self.subTest(user=user.username):
                self.login(user)
                self.assertEqual(page_url() in self.client.get(chooser).content.decode(), shown)
        sst.set_entitlement(self.tenant, FEATURE, False)
        self.login(self.both)
        self.assertNotIn(page_url(), self.client.get(chooser).content.decode())


class IsolationTests(ViewTestCase):
    def setUp(self):
        super().setUp()
        with schema_context('public'):
            theme = Theme.objects.create(name=f's{self.other.pk}-acme-test-b', display_name='ACME-TEST B',
                                         tier=Theme.TIER_STORE, owner_tenant=self.other)
            self.b_version = ThemeVersion.objects.create(theme=theme, version='1.0.0', manifest={}, sha256='0' * 64,
                                                         key_id='acme-test-key-store')
            self.b_job = ThemeUploadJob.objects.create(tenant=self.other, theme=theme)

    def test_store_a_staff_get_404_for_store_b_ids(self):
        self.login(self.both)
        self.assertEqual(self.client.get(job_url(self.b_job.pk)).status_code, 404)
        self.assertEqual(self.client.get(job_url(uuid.uuid4())).status_code, 404)
        self.assertEqual(self.client.get(detail_url(self.b_version.pk)).status_code, 404)
        for action in views.ACTIONS:
            with self.subTest(action=action):
                response = self.client.post(action_url(self.b_version.pk, action), {'lock_version': ''})
                self.assertEqual(response.status_code, 404)
        self.b_version.refresh_from_db()
        self.assertEqual(self.b_version.status, ThemeVersion.STATUS_INSTALLED)
        self.assertNotIn(self.b_version.theme.display_name, self.client.get(page_url()).content.decode())

    def test_store_b_staff_get_404_for_store_a_ids(self):
        a_job = self.upload_and_process()
        a_version = self.version_of(a_job)
        from apps.subscriptions.testing import put_on_unlimited_tier
        put_on_unlimited_tier(self.other)
        sst.enable_store(self.other)
        b_staff = sst.fake_user(880011, PERM_UPLOAD, PERM_PUBLISH)
        factory = RequestFactory()

        def call(view, request, **kwargs):
            request.user = b_staff
            request.tenant = self.other
            return view.as_view()(request, **kwargs)

        with sst.as_store(self.other):
            with self.assertRaises(Http404):
                call(views.JobStatusView, factory.get('/'), job_id=a_job.pk)
            with self.assertRaises(Http404):
                call(views.VersionDetailView, factory.get('/'), pk=a_version.pk)
            for action in views.ACTIONS:
                with self.subTest(action=action), self.assertRaises(Http404):
                    call(views.VersionActionView, factory.post('/', {'lock_version': ''}), pk=a_version.pk,
                         action=action)
        a_version.refresh_from_db()
        self.assertEqual(a_version.status, ThemeVersion.STATUS_INSTALLED)
        self.assertFalse(TenantThemePin.objects.filter(tenant=self.other).exists())


class JobStatusTests(ViewTestCase):
    def test_status_json_has_only_status_and_errors(self):
        self.login(self.uploader)
        job = self.process(self.upload(sst.store_zip(extra={'templates/acme-test-bad.html': b'{% load os %}'})))
        response = self.client.get(job_url(job.pk))
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(set(body), {'status', 'errors'})
        self.assertEqual(body['status'], ThemeUploadJob.STATUS_FAILED)
        self.assertTrue(body['errors'])
        for error in body['errors']:
            self.assertEqual(set(error), {'path', 'line', 'rule', 'message'})
        self.assertNotIn('{% load os %}', response.content.decode())

    def test_failed_job_errors_listed_on_the_page(self):
        self.login(self.uploader)
        job = self.process(self.upload(sst.store_zip(extra={'templates/acme-test-bad.html': b'{% load os %}'})))
        content = self.client.get(page_url()).content.decode()
        error = job.errors[0]
        self.assertIn(error['rule'], content)
        self.assertNotIn('{% load os %}', content)


class UploadSizeTests(ViewTestCase):
    def setUp(self):
        super().setUp()
        sst.set_entitlement(self.tenant, LIMIT_MAX_BYTES, 1000)
        self.quarantine = self.fresh_quarantine()
        self.login(self.uploader)

    def test_body_over_limit_plus_one_mb_is_413_before_reading(self):
        with mock.patch.object(store_services, 'start_upload') as start:
            response = self.post_upload(b'PK\x03\x04' + b'0' * (1000 + MB + 10))
        self.assertEqual(response.status_code, 413)
        start.assert_not_called()
        self.assertEqual(files_under(self.quarantine), [])
        self.assertFalse(ThemeUploadJob.objects.for_store(self.tenant).exists())

    def test_file_over_limit_is_413_and_nothing_written(self):
        response = self.post_upload(b'PK\x03\x04' + b'0' * 5000)
        self.assertEqual(response.status_code, 413)
        self.assertEqual(files_under(self.quarantine), [])
        self.assertFalse(ThemeUploadJob.objects.for_store(self.tenant).exists())

    def test_413_is_json_for_ajax(self):
        response = self.post_upload(b'PK\x03\x04' + b'0' * 5000, HTTP_ACCEPT='application/json')
        self.assertEqual(response.status_code, 413)
        self.assertIn('error', response.json())

    def test_content_length_checks(self):
        factory = RequestFactory()
        request = factory.post('/', data=b'x', content_type='application/octet-stream')
        del request.META['CONTENT_LENGTH']
        self.assertEqual(views.content_length_status(request, 1000), 411)
        for value in ('abc', '-1', ''):
            request.META['CONTENT_LENGTH'] = value
            self.assertEqual(views.content_length_status(request, 1000), 400 if value else 411)
        request.META['CONTENT_LENGTH'] = str(1000 + MB + 1)
        self.assertEqual(views.content_length_status(request, 1000), 413)
        request.META['CONTENT_LENGTH'] = str(1000 + MB)
        self.assertIsNone(views.content_length_status(request, 1000))

    def test_effective_max_is_the_smaller_of_plan_and_scanner(self):
        with override_settings(THEME_CLAMD_STREAM_MAX_BYTES=500):
            self.assertEqual(store_services.max_upload_bytes(self.tenant), 500)
        self.assertEqual(store_services.max_upload_bytes(self.tenant), 1000)
        sst.set_entitlement(self.tenant, LIMIT_MAX_BYTES, None)
        with override_settings(THEME_CLAMD_STREAM_MAX_BYTES=700):
            self.assertEqual(store_services.max_upload_bytes(self.tenant), 700)


class CsrfTests(ViewTestCase):
    def test_upload_without_token_is_403_and_nothing_written(self):
        quarantine = self.fresh_quarantine()
        client = TenantClient(self.tenant, enforce_csrf_checks=True)
        client.force_login(self.uploader)
        response = self.post_upload(sst.store_zip(), client=client)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(files_under(quarantine), [])
        self.assertFalse(ThemeUploadJob.objects.for_store(self.tenant).exists())

    def test_upload_with_token_works(self):
        self.fresh_quarantine()
        client = TenantClient(self.tenant, enforce_csrf_checks=True)
        client.force_login(self.uploader)
        client.get(page_url())
        token = client.cookies['csrftoken'].value
        response = self.post_upload(sst.store_zip(), client=client, HTTP_X_CSRFTOKEN=token)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(ThemeUploadJob.objects.for_store(self.tenant).count(), 1)

    def test_actions_without_token_are_403(self):
        version = self.version_of(self.upload_and_process())
        client = TenantClient(self.tenant, enforce_csrf_checks=True)
        client.force_login(self.both)
        self.assertEqual(client.post(action_url(version.pk, 'submit')).status_code, 403)
        version.refresh_from_db()
        self.assertEqual(version.status, ThemeVersion.STATUS_INSTALLED)


class LockVersionTests(ViewTestCase):
    def test_stale_make_live_redirects_to_the_page_with_the_conflict(self):
        """Never re-render the page at the action URL: its forms and links would then post to the action view."""
        first = self.approved_version(name='acme-test-first')
        second = self.approved_version(name='acme-test-second')
        services.pin(first, user=self.publisher, lock_version=None)
        self.login(self.publisher)
        response = self.client.post(action_url(second.pk, 'make_live'), {'lock_version': '7'})
        self.assertRedirects(response, page_url(), fetch_redirect_response=False)
        self.assertContains(self.client.get(page_url()), 'changed by someone else')
        pin = TenantThemePin.objects.get(tenant=self.tenant)
        self.assertEqual((pin.version_id, pin.lock_version), (first.pk, 1))

    def test_stale_make_live_is_409_json_for_ajax(self):
        first = self.approved_version(name='acme-test-first')
        second = self.approved_version(name='acme-test-second')
        services.pin(first, user=self.publisher, lock_version=None)
        self.login(self.publisher)
        response = self.client.post(action_url(second.pk, 'make_live'), {'lock_version': '7'},
                                    HTTP_ACCEPT='application/json')
        self.assertEqual(response.status_code, 409)
        self.assertIn('changed by someone else', response.json()['error'])
        self.assertEqual(TenantThemePin.objects.get(tenant=self.tenant).version_id, first.pk)

    def test_make_live_and_rollback_with_current_lock(self):
        first = self.approved_version(name='acme-test-first')
        second = self.approved_version(name='acme-test-second')
        self.login(self.publisher)
        self.assertEqual(self.client.post(action_url(first.pk, 'make_live'), {'lock_version': ''}).status_code, 302)
        self.assertEqual(self.client.post(action_url(second.pk, 'make_live'), {'lock_version': '1'}).status_code, 302)
        content = self.client.get(page_url()).content.decode()
        self.assertIn(action_url(second.pk, 'rollback'), content)
        response = self.client.post(action_url(second.pk, 'rollback'), {'lock_version': '1'})  # stale
        self.assertRedirects(response, page_url(), fetch_redirect_response=False)
        self.assertEqual(TenantThemePin.objects.get(tenant=self.tenant).version_id, second.pk)
        self.assertEqual(self.client.post(action_url(second.pk, 'rollback'), {'lock_version': '2'}).status_code, 302)
        self.assertEqual(TenantThemePin.objects.get(tenant=self.tenant).version_id, first.pk)

    def test_rollback_only_from_the_live_version(self):
        first = self.approved_version(name='acme-test-first')
        second = self.approved_version(name='acme-test-second')
        services.pin(first, user=self.publisher, lock_version=None)
        services.pin(second, user=self.publisher, lock_version=1)
        self.login(self.publisher)
        response = self.client.post(action_url(first.pk, 'rollback'), {'lock_version': '2'},
                                    HTTP_ACCEPT='application/json')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(TenantThemePin.objects.get(tenant=self.tenant).version_id, second.pk)


class RenderingTests(ViewTestCase):
    def test_page_never_renders_template_source(self):
        version = self.version_of(self.upload_and_process(extra=MARKER_FILE))
        self.assertIn('templates/partials/acme-test-marker.html', version.review_report['added'])
        self.login(self.both)
        for url in (page_url(), detail_url(version.pk)):
            with self.subTest(url=url):
                content = self.client.get(url).content.decode()
                self.assertNotIn(MARKER, content)
                self.assertNotIn('{{ item.title }}', content)
                self.assertNotIn('acme-test-card', content)

    def test_rejected_version_shows_the_reviewer_note(self):
        version = self.version_of(self.upload_and_process())
        store_services.submit(version, user=self.uploader)
        with schema_context('public'):
            store_services.reject(version, 'ACME-TEST <b>fix</b> the footer', user=platform_superuser())
        self.login(self.uploader)
        for url in (page_url(), detail_url(version.pk)):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertContains(response, 'ACME-TEST &lt;b&gt;fix&lt;/b&gt; the footer')
                self.assertNotContains(response, '<b>fix</b>')

    def test_lint_findings_rendered_as_path_line_rule_message(self):
        version = self.version_of(self.upload_and_process())
        version.review_report = {**version.review_report, 'lint': [
            {'path': 'templates/acme-test.html', 'line': 3, 'rule': 'acme-test-rule', 'message': 'ACME-TEST <i>'}]}
        with schema_context('public'):
            version.save(update_fields=['review_report'])
        self.login(self.uploader)
        response = self.client.get(detail_url(version.pk))
        self.assertContains(response, 'templates/acme-test.html:3 acme-test-rule ACME-TEST &lt;i&gt;')

    def test_get_page_queries_are_bounded(self):
        for index in range(3):
            self.upload_and_process(name=f'acme-test-q{index}')
        self.login(self.both)
        self.client.get(page_url())  # warm per-process caches (entitlements, content types)
        with CaptureQueriesContext(connection) as small:
            self.assertEqual(self.client.get(page_url()).status_code, 200)
        for index in range(3, 8):
            self.upload_and_process(name=f'acme-test-q{index}')
        with CaptureQueriesContext(connection) as large:
            self.assertEqual(self.client.get(page_url()).status_code, 200)
        # django-tenants adds a SET search_path before each query; count the real ones. Constant in the number of
        # versions and jobs (no per-row queries), and bounded overall (most of it is the shared dashboard chrome).
        small_sql, large_sql = real_queries(small), real_queries(large)
        self.assertEqual(len(large_sql), len(small_sql), large_sql)
        self.assertLessEqual(len(large_sql), 28, large_sql)

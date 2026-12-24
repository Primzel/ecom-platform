"""Platform review admin for store-uploaded themes (AC-3, AC-6, AU-12, SI-10). All data is obviously fake (ACME-TEST).

Requests go through the admin URLs (resolve -> admin_site.admin_view), so CSRF, the admin login gate and the
ModelAdmin permission checks all run as they do in production.
"""
import datetime
from unittest import mock

from django.contrib.admin.sites import site
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.contrib.messages import get_messages
from django.contrib.messages.storage.fallback import FallbackStorage
from django.core.exceptions import ImproperlyConfigured, PermissionDenied
from django.db import connection
from django.http import Http404, HttpResponseNotFound
from django.test import RequestFactory, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import resolve, reverse
from django.utils import timezone

from apps.dashboard.configurable_menu.tests.utils import TenantTestCase
from apps.themes.models import StoreThemeReview, TenantThemePin, Theme, ThemeVersion
from apps.themes.testing import ThemeTestMixin
from apps.themes.tests.test_store_services import enable_store

PLATFORM_HOST = 'platform.example.test'
STORE_HOST = 'shop.example.test'
HOSTILE = '<script>alert(1)</script>'
SANDBOX = 'apps.themes.admin.services.sandbox_preview_url'


def report(**overrides):
    data = {
        'added': ['templates/acme-test-new.html'], 'changed': ['templates/acme-test-changed.html'],
        'removed': ['templates/acme-test-gone.html'], 'unchanged_count': 7,
        'binaries': [{'path': 'static/img/acme-test.png', 'sha256': 'ab' * 32, 'size': 1234, 'status': 'added'}],
        'diffs': {'templates/acme-test-changed.html': ['--- a/templates/acme-test-changed.html',
                                                       '+++ b/templates/acme-test-changed.html',
                                                       f'+{HOSTILE}']},
        'truncated': True,
        'lint': [{'path': 'templates/acme-test-new.html', 'line': 3, 'rule': 'acme-test-rule',
                  'message': 'acme-test lint message'}],
        'scan': {'clean': True, 'signature': None},
        'previous_version': None,
    }
    data.update(overrides)
    return data


class ReviewAdminTestCase(ThemeTestMixin, TenantTestCase):
    def setUp(self):
        super().setUp()
        settings = override_settings(
            PLATFORM_ADMIN_HOSTS=[PLATFORM_HOST], ALLOWED_HOSTS=[PLATFORM_HOST, STORE_HOST],
            STORAGES={'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
                      'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'}})
        settings.enable()
        self.addCleanup(settings.disable)
        enable_store(self.tenant)
        self.store_superuser = self.make_user('acme-test-store-root', superuser=True)  # on the store schema
        connection.set_schema_to_public()
        self.addCleanup(connection.set_tenant, self.tenant)
        self.theme = Theme.objects.create(name=f's{self.tenant.pk}-acme-test-store', display_name='acme-test store',
                                          tier=Theme.TIER_STORE, owner_tenant=self.tenant)
        self.submitted = self.make_version('1.0.0', ThemeVersion.STATUS_SUBMITTED)
        self.reviewer = self.make_user('acme-test-reviewer', 'themes.review_store_theme')
        self.platform_superuser = self.make_user('acme-test-platform-root', superuser=True)
        self.plain_staff = self.make_user('acme-test-plain-staff')
        self.factory = RequestFactory()

    def make_user(self, username, *perms, superuser=False, staff=True):
        user = get_user_model().objects.create_user(username=username, email=f'{username}@example.test',
                                                    password=None)
        user.is_staff, user.is_superuser = staff, superuser
        user.save()
        for perm in perms:
            app_label, codename = perm.split('.')
            user.user_permissions.add(Permission.objects.get(codename=codename, content_type__app_label=app_label))
        return get_user_model().objects.get(pk=user.pk)

    def make_version(self, number, status, theme=None, **fields):
        fields.setdefault('review_report', report())
        return ThemeVersion.objects.create(theme=theme or self.theme, version=number, manifest={},
                                           sha256='0' * 64, key_id='acme-test-key-store', status=status,
                                           uploaded_by_id=880001, **fields)

    def url(self, name, *args):
        return reverse(f'admin:themes_storethemereview_{name}', args=args)

    def call(self, path, user, method='get', data=None, host=PLATFORM_HOST, csrf=False):
        path, _, query = path.partition('?')
        if query:
            data = dict(pair.split('=', 1) for pair in query.split('&'))
        request = getattr(self.factory, method)(path, data or {}, HTTP_HOST=host)
        request.user = user
        request.session = {}
        request._messages = FallbackStorage(request)
        if not csrf:
            request._dont_enforce_csrf_checks = True
        match = resolve(path)
        try:
            response = match.func(request, *match.args, **match.kwargs)
        except Http404:
            response = HttpResponseNotFound()
        if hasattr(response, 'render'):
            response.render()
        response.wsgi_request = request
        return response

    def messages(self, response):
        return [str(message) for message in get_messages(response.wsgi_request)]

    def model_admin(self):
        return site._registry[StoreThemeReview]


class AccessTests(ReviewAdminTestCase):
    def test_permission_exists_on_proxy(self):
        self.assertTrue(Permission.objects.filter(codename='review_store_theme', content_type__app_label='themes',
                                                  content_type__model='storethemereview').exists())
        self.assertTrue(StoreThemeReview._meta.proxy)

    def assert_no_access(self, user, host=PLATFORM_HOST):
        request = self.factory.get('/admin/', HTTP_HOST=host)
        request.user = user
        model_admin = self.model_admin()
        self.assertFalse(model_admin.has_module_permission(request))
        self.assertFalse(model_admin.has_view_permission(request))
        self.assertFalse(model_admin.has_change_permission(request))
        self.assertFalse(model_admin.has_add_permission(request))
        self.assertFalse(model_admin.has_delete_permission(request))
        for path, method in ((self.url('changelist'), 'get'), (self.url('change', self.submitted.pk), 'get'),
                             (self.url('approve', self.submitted.pk), 'post'),
                             (self.url('reject', self.submitted.pk), 'post'),
                             (self.url('sandbox', self.submitted.pk), 'get')):
            with self.subTest(path=path):
                try:
                    response = self.call(path, user, method, {'note': 'acme-test note'}, host=host)
                except PermissionDenied:
                    continue
                self.assertIn(response.status_code, (302, 403, 404))
                if response.status_code == 302:  # the admin login redirect, never a success
                    self.assertIn('/login/', response['Location'])
        self.submitted.refresh_from_db()
        self.assertEqual(self.submitted.status, ThemeVersion.STATUS_SUBMITTED)

    def test_unavailable_on_store_schema_even_for_store_superuser(self):
        connection.set_tenant(self.tenant)
        self.assert_no_access(self.store_superuser)
        self.assert_no_access(self.store_superuser, host=STORE_HOST)

    def test_unavailable_on_non_platform_host(self):
        self.assert_no_access(self.platform_superuser, host=STORE_HOST)
        self.assert_no_access(self.reviewer, host=STORE_HOST)

    def test_staff_without_permission_gets_403(self):
        self.assert_no_access(self.plain_staff)
        with self.assertRaises(PermissionDenied):
            self.call(self.url('changelist'), self.plain_staff)

    def test_reviewer_and_platform_superuser_have_access(self):
        for user in (self.reviewer, self.platform_superuser):
            with self.subTest(user=user.username):
                request = self.factory.get('/admin/', HTTP_HOST=PLATFORM_HOST)
                request.user = user
                model_admin = self.model_admin()
                self.assertTrue(model_admin.has_module_permission(request))
                self.assertTrue(model_admin.has_view_permission(request))
                self.assertFalse(model_admin.has_add_permission(request))
                self.assertFalse(model_admin.has_delete_permission(request))
                self.assertEqual(self.call(self.url('changelist'), user).status_code, 200)

    def test_reviewer_cannot_use_the_platform_registry_admin(self):
        request = self.factory.get('/admin/', HTTP_HOST=PLATFORM_HOST)
        request.user = self.reviewer
        self.assertFalse(site._registry[ThemeVersion].has_view_permission(request))


class ListTests(ReviewAdminTestCase):
    def setUp(self):
        super().setUp()
        self.approved = self.make_version('0.9.0', ThemeVersion.STATUS_APPROVED)
        self.rejected = self.make_version('0.8.0', ThemeVersion.STATUS_REJECTED)
        self.archived = self.make_version('0.7.0', ThemeVersion.STATUS_ARCHIVED)
        self.installed = self.make_version('0.6.0', ThemeVersion.STATUS_INSTALLED)
        platform = Theme.objects.create(name='acme-test-platform', display_name='ACME-TEST', tier=Theme.TIER_PLATFORM)
        self.platform_version = self.make_version('1.0.0', ThemeVersion.STATUS_SUBMITTED, theme=platform)

    def listed(self, query=''):
        response = self.call(self.url('changelist') + query, self.reviewer)
        self.assertEqual(response.status_code, 200)
        return list(response.context_data['cl'].result_list)

    def test_default_list_is_submitted_store_versions_only(self):
        self.assertEqual([v.pk for v in self.listed()], [self.submitted.pk])

    def test_status_filter(self):
        for status, version in (('approved', self.approved), ('rejected', self.rejected),
                                ('archived', self.archived)):
            with self.subTest(status=status):
                self.assertEqual([v.pk for v in self.listed(f'?review_status={status}')], [version.pk])
        # Anything else falls back to the queue, never to platform or installed versions.
        self.assertEqual([v.pk for v in self.listed('?review_status=installed')], [self.submitted.pk])

    def test_oldest_submitted_first(self):
        newer = self.make_version('2.0.0', ThemeVersion.STATUS_SUBMITTED)
        ThemeVersion.objects.filter(pk=newer.pk).update(submitted_at=timezone.now())
        ThemeVersion.objects.filter(pk=self.submitted.pk).update(
            submitted_at=timezone.now() - datetime.timedelta(days=1))
        self.assertEqual([v.pk for v in self.listed()], [self.submitted.pk, newer.pk])

    def test_changelist_query_count_does_not_grow_with_rows(self):
        self.listed()  # warm permission caches and content types
        with CaptureQueriesContext(connection) as one:
            self.listed()
        for number in ('3.0.0', '3.1.0', '3.2.0', '3.3.0'):
            self.make_version(number, ThemeVersion.STATUS_SUBMITTED)
        with CaptureQueriesContext(connection) as five:
            self.assertEqual(len(self.listed()), 5)
        self.assertEqual(len(one), len(five))
        self.assertLessEqual(len(five), 4)  # count + page (each with django-tenants' search_path)

    def test_changelist_shows_schema_not_domain(self):
        response = self.call(self.url('changelist'), self.reviewer)
        self.assertContains(response, self.tenant.schema_name)
        self.assertNotContains(response, self.tenant.get_primary_domain().domain)


class DetailTests(ReviewAdminTestCase):
    def detail(self, user=None, version=None):
        response = self.call(self.url('change', (version or self.submitted).pk), user or self.reviewer)
        self.assertEqual(response.status_code, 200)
        return response

    def test_renders_report(self):
        response = self.detail()
        for text in ('templates/acme-test-new.html', 'templates/acme-test-changed.html',
                     'templates/acme-test-gone.html', 'static/img/acme-test.png', 'ab' * 32, '1234',
                     'acme-test-rule', 'acme-test lint message', 'templates/acme-test-new.html:3'):
            self.assertContains(response, text)
        self.assertContains(response, 'truncated')
        self.assertContains(response, '7')
        self.assertIn('themes/admin/review_detail.html', response.template_name)

    def test_diff_is_autoescaped(self):
        response = self.detail()
        self.assertNotContains(response, HOSTILE)
        self.assertContains(response, '&lt;script&gt;alert(1)&lt;/script&gt;')

    def test_hostile_strings_everywhere_are_escaped(self):
        hostile = report(added=[HOSTILE], lint=[{'path': HOSTILE, 'line': 1, 'rule': HOSTILE, 'message': HOSTILE}],
                         binaries=[{'path': HOSTILE, 'sha256': HOSTILE, 'size': 1, 'status': 'added'}],
                         diffs={HOSTILE: [HOSTILE]}, scan={'clean': False, 'signature': HOSTILE})
        version = self.make_version('1.5.0', ThemeVersion.STATUS_SUBMITTED, review_report=hostile,
                                    review_note=HOSTILE)
        response = self.detail(version=version)
        self.assertNotContains(response, HOSTILE)
        self.assertContains(response, 'Infected')

    def test_template_syntax_in_report_is_not_rendered(self):
        version = self.make_version('1.6.0', ThemeVersion.STATUS_SUBMITTED,
                                    review_report=report(diffs={'templates/acme-test.html': ['+{{ 7|add:"1" }}']}))
        response = self.detail(version=version)
        self.assertContains(response, '{{ 7|add:&quot;1&quot; }}')

    def test_malformed_report_does_not_500(self):
        version = self.make_version('1.7.0', ThemeVersion.STATUS_SUBMITTED,
                                    review_report={'added': 'nope', 'diffs': ['x'], 'lint': [1], 'binaries': [None]})
        self.detail(version=version)

    def test_shows_schema_name_only(self):
        response = self.detail()
        self.assertContains(response, self.tenant.schema_name)
        self.assertNotContains(response, self.tenant.get_primary_domain().domain)
        self.assertNotContains(response, self.tenant.name)  # the store's name ('ACME-TEST')
        self.assertNotContains(response, '@example.test')

    def test_buttons(self):
        response = self.detail()
        self.assertContains(response, self.url('approve', self.submitted.pk))
        self.assertContains(response, self.url('reject', self.submitted.pk))
        self.assertContains(response, self.url('sandbox', self.submitted.pk))
        self.assertContains(response, 'csrfmiddlewaretoken')

    def test_platform_version_is_404(self):
        platform = Theme.objects.create(name='acme-test-platform', display_name='ACME-TEST', tier=Theme.TIER_PLATFORM)
        version = self.make_version('1.0.0', ThemeVersion.STATUS_SUBMITTED, theme=platform)
        response = self.call(self.url('change', version.pk), self.reviewer)
        self.assertIn(response.status_code, (302, 404))  # the admin redirects a missing object to the index

    def test_post_to_detail_changes_nothing(self):
        response = self.call(self.url('change', self.submitted.pk), self.reviewer, 'post',
                             {'status': 'approved', 'review_note': 'acme-test'})
        self.assertEqual(response.status_code, 405)
        self.submitted.refresh_from_db()
        self.assertEqual((self.submitted.status, self.submitted.review_note), (ThemeVersion.STATUS_SUBMITTED, ''))


class DecisionTests(ReviewAdminTestCase):
    def test_reviewer_can_approve(self):
        with self.assertLogs('primzel.audit') as logs:
            response = self.call(self.url('approve', self.submitted.pk), self.reviewer, 'post')
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response['Location'], self.url('change', self.submitted.pk))
        self.submitted.refresh_from_db()
        self.assertEqual((self.submitted.status, self.submitted.reviewed_by_id),
                         (ThemeVersion.STATUS_APPROVED, self.reviewer.pk))
        self.assertTrue(any('action=approve' in line and 'result=ok' in line for line in logs.output))
        self.assertTrue(any('Approved' in message for message in self.messages(response)))

    def test_reviewer_can_reject_with_note(self):
        response = self.call(self.url('reject', self.submitted.pk), self.reviewer, 'post',
                             {'note': 'acme-test: please remove the inline script'})
        self.assertEqual(response.status_code, 302)
        self.submitted.refresh_from_db()
        self.assertEqual((self.submitted.status, self.submitted.review_note),
                         (ThemeVersion.STATUS_REJECTED, 'acme-test: please remove the inline script'))

    def test_reject_without_note_shows_error(self):
        for note in ('', '   '):
            with self.subTest(note=note):
                response = self.call(self.url('reject', self.submitted.pk), self.reviewer, 'post', {'note': note})
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, 'This field is required')
                self.submitted.refresh_from_db()
                self.assertEqual(self.submitted.status, ThemeVersion.STATUS_SUBMITTED)

    def test_approve_and_reject_need_csrf(self):
        for name, data in (('approve', {}), ('reject', {'note': 'acme-test'})):
            with self.subTest(name=name):
                response = self.call(self.url(name, self.submitted.pk), self.reviewer, 'post', data, csrf=True)
                self.assertEqual(response.status_code, 403)
        self.submitted.refresh_from_db()
        self.assertEqual(self.submitted.status, ThemeVersion.STATUS_SUBMITTED)

    def test_approve_and_reject_refuse_get(self):
        for name in ('approve', 'reject'):
            with self.subTest(name=name):
                self.assertEqual(self.call(self.url(name, self.submitted.pk), self.reviewer).status_code, 405)

    def test_approving_a_non_submitted_version_shows_error(self):
        approved = self.make_version('0.9.0', ThemeVersion.STATUS_APPROVED)
        response = self.call(self.url('approve', approved.pk), self.reviewer, 'post')
        self.assertEqual(response.status_code, 302)
        self.assertTrue(any('Only a submitted' in message for message in self.messages(response)))
        approved.refresh_from_db()
        self.assertEqual(approved.reviewed_by_id, None)

    def test_service_layer_rechecks(self):
        # Even if the admin gate were bypassed, the service refuses a user without the permission.
        from apps.themes import store_services
        with self.assertRaises(PermissionDenied), self.assertLogs('primzel.audit'):
            store_services.approve_store(self.submitted, user=self.plain_staff)

    def test_platform_version_cannot_be_approved_here(self):
        platform = Theme.objects.create(name='acme-test-platform', display_name='ACME-TEST', tier=Theme.TIER_PLATFORM)
        version = self.make_version('1.0.0', ThemeVersion.STATUS_SUBMITTED, theme=platform)
        response = self.call(self.url('approve', version.pk), self.reviewer, 'post')
        self.assertEqual(response.status_code, 404)


class SandboxTests(ReviewAdminTestCase):
    def test_redirects_to_sandbox_url(self):
        with mock.patch(SANDBOX, return_value='https://sandbox.example.test/?theme_review=acme-test') as fn:
            response = self.call(self.url('sandbox', self.submitted.pk), self.reviewer)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response['Location'], 'https://sandbox.example.test/?theme_review=acme-test')
        self.assertEqual(fn.call_args.kwargs['user'], self.reviewer)
        self.assertEqual(fn.call_args.args[0].pk, self.submitted.pk)

    def test_missing_sandbox_shows_error_not_500(self):
        with mock.patch(SANDBOX, side_effect=ImproperlyConfigured('acme-test')):
            response = self.call(self.url('sandbox', self.submitted.pk), self.reviewer)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response['Location'], self.url('change', self.submitted.pk))
        self.assertTrue(any('sandbox' in message.lower() for message in self.messages(response)))

    def test_real_service_without_sandbox_configured(self):
        with override_settings(THEME_REVIEW_SANDBOX_SCHEMA='acme_test_missing_sandbox'), \
                self.assertLogs('primzel.audit'):
            response = self.call(self.url('sandbox', self.submitted.pk), self.reviewer)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response['Location'], self.url('change', self.submitted.pk))


class ThemeVersionAdminTests(ReviewAdminTestCase):
    def setUp(self):
        super().setUp()
        self.model_admin_ = site._registry[ThemeVersion]

    def request(self):
        request = self.factory.post('/admin/', HTTP_HOST=PLATFORM_HOST)
        request.user = self.platform_superuser
        request.session = {}
        request._messages = FallbackStorage(request)
        return request

    def test_approve_action_skips_store_versions(self):
        request = self.request()
        with mock.patch('apps.themes.admin.services.approve') as approve:
            self.model_admin_.approve_versions(request, ThemeVersion.objects.filter(pk=self.submitted.pk))
        approve.assert_not_called()  # excluded in the admin, before the service (which refuses them too)
        self.submitted.refresh_from_db()
        self.assertEqual(self.submitted.status, ThemeVersion.STATUS_SUBMITTED)
        self.assertTrue(any('Store theme review' in str(m) for m in get_messages(request)))

    def test_revoke_store_version_keeps_pinned_guard(self):
        approved = self.make_version('0.9.0', ThemeVersion.STATUS_APPROVED)
        TenantThemePin.objects.update_or_create(tenant=self.tenant, defaults={'version': approved})
        request = self.request()
        with self.assertLogs('primzel.audit'):
            self.model_admin_.revoke_versions(request, ThemeVersion.objects.filter(pk=approved.pk))
        approved.refresh_from_db()
        self.assertEqual(approved.status, ThemeVersion.STATUS_APPROVED)
        TenantThemePin.objects.filter(version=approved).delete()
        with self.assertLogs('primzel.audit'):
            self.model_admin_.revoke_versions(self.request(), ThemeVersion.objects.filter(pk=approved.pk))
        approved.refresh_from_db()
        self.assertEqual(approved.status, ThemeVersion.STATUS_REVOKED)

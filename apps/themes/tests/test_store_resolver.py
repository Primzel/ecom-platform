"""Resolver for store-tier themes: store previews, store-tier fallback and the reviewer sandbox (AC-3, AC-4, SC-7).
All data is obviously fake (ACME-TEST)."""
import time
from contextlib import contextmanager
from types import SimpleNamespace
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth.models import AnonymousUser
from django.contrib.sessions.backends.signed_cookies import SessionStore
from django.core.exceptions import ImproperlyConfigured, PermissionDenied
from django.core.signing import TimestampSigner
from django.db import connection
from django.http import Http404
from django.template import Context, Template, TemplateDoesNotExist
from django.template.loader import get_template, render_to_string
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django_tenants.test.client import TenantClient
from django_tenants.utils import get_public_schema_name, schema_context

from apps.dashboard.store_themes.constants import FEATURE, PERM_PUBLISH, PERM_UPLOAD
from apps.themes import resolver, services, store_services
from apps.themes.cache import get_cache
from apps.themes.checks import check_review_sandbox_schema
from apps.themes.errors import NotAllowed, ThemeUnavailable
from apps.themes.models import TenantThemeAllowance, TenantThemePin, Theme, ThemeVersion
from apps.themes.resolver import ActiveThemeMiddleware, pinned_theme, preview_runs_js, resolve
from apps.themes.testing import platform_superuser
from apps.themes.tests.test_loader import themed_source
from apps.themes.tests.test_views import use_plain_storages
from apps.themes.tests.test_store_services import (StoreServiceTestCase, as_store, enable_store, fake_user,
                                                   set_entitlement, store_user)

PREVIEW = services.PREVIEW_SESSION_KEY
SANDBOX = 'acme_test_store_b'
CARD = 'partials/acme-test-card.html'


def make_request(user=None, session=None, get=None):
    return SimpleNamespace(user=user or AnonymousUser(), session=SessionStore() if session is None else session,
                           GET=get or {})


def review_token(pk):
    return TimestampSigner(salt='themes.review').sign_object({'v': pk})


def audit_lines(logs, action):
    return [line for line in logs.output if f'action={action} ' in line]


class StoreResolverTestCase(StoreServiceTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.v1 = cls.install_theme(themed_source('one', {'registration/logged_out.html': 'ACME-TEST themed'}),
                                   version='1.0.0', tenant=cls.tenant)

    def store_version(self, version='1.0.0', status=ThemeVersion.STATUS_INSTALLED):
        theme_version = self.version_of_number(self.upload_and_process(version), version)
        if status in (ThemeVersion.STATUS_SUBMITTED, ThemeVersion.STATUS_APPROVED):
            store_services.submit(theme_version, user=self.uploader)
        if status == ThemeVersion.STATUS_APPROVED:
            with schema_context('public'):
                store_services.approve_store(theme_version, user=platform_superuser())
        if status not in (ThemeVersion.STATUS_INSTALLED, ThemeVersion.STATUS_SUBMITTED,
                          ThemeVersion.STATUS_APPROVED):
            ThemeVersion.objects.filter(pk=theme_version.pk).update(status=status)
        theme_version.refresh_from_db()
        return theme_version

    def render_in_request(self, name, request=None, times=1):
        out = []

        def view(req):
            for _ in range(times):
                out.append(render_to_string(name))
            return 'response'

        ActiveThemeMiddleware(view)(request or make_request())
        return out[-1]

    def origin_in_request(self, name, request=None):
        out = []
        ActiveThemeMiddleware(lambda req: out.append(get_template(name).origin.name) or 'response')(
            request or make_request())
        return out[0]

    def setup_other_subscription(self):
        from apps.subscriptions.testing import put_on_unlimited_tier
        put_on_unlimited_tier(self.other)
        enable_store(self.other)


class StorePreviewTests(StoreResolverTestCase):
    def test_owner_upload_staff_previews_installed(self):
        version = self.store_version()
        session = SessionStore()
        with self.assertLogs('primzel.audit') as logs:
            services.start_preview(SimpleNamespace(user=self.uploader, session=session), version)
        self.assertIn('action=preview_start', logs.output[-1])
        self.assertIn('result=ok', logs.output[-1])
        self.assertEqual(session[PREVIEW], version.pk)
        request = make_request(self.uploader, session)
        self.assertEqual(resolve(request).pk, version.pk)
        self.assertTrue(request.theme_preview_runs_js)
        self.assertFalse(request.theme_review_sandbox)

    def test_submitted_and_approved_are_previewable(self):
        for status in (ThemeVersion.STATUS_SUBMITTED, ThemeVersion.STATUS_APPROVED):
            with self.subTest(status):
                version = self.store_version('1.0.0' if status == 'submitted' else '1.1.0', status)
                session = SessionStore()
                with self.assertLogs('primzel.audit'):
                    services.start_preview(SimpleNamespace(user=self.uploader, session=session), version)
                self.assertEqual(resolve(make_request(self.uploader, session)).pk, version.pk)

    def test_publisher_previews_without_js(self):
        version = self.store_version()
        session = SessionStore()
        session[PREVIEW] = version.pk
        request = make_request(self.publisher, session)
        self.assertEqual(resolve(request).pk, version.pk)
        self.assertFalse(request.theme_preview_runs_js)

    def test_staff_without_permission_or_feature_is_refused_and_cleared(self):
        version = self.store_version()
        plain = store_user('acme-test-plain')
        for user, feature in ((plain, True), (self.uploader, False)):
            with self.subTest(user=user.username, feature=feature):
                set_entitlement(self.tenant, FEATURE, feature)
                session = SessionStore()
                session[PREVIEW] = version.pk
                with self.assertLogs('primzel.audit') as logs:
                    self.assertIsNone(resolve(make_request(user, session)))
                self.assertNotIn(PREVIEW, session)
                denied = audit_lines(logs, 'preview_denied')
                self.assertEqual(len(denied), 1)
                self.assertIn('result=denied', denied[0])
                self.assertIn(f'target_id={version.pk}', denied[0])
                with self.assertRaises(PermissionDenied), self.assertLogs('primzel.audit') as logs:
                    services.start_preview(SimpleNamespace(user=user, session=SessionStore()), version)
                self.assertIn('result=denied', logs.output[-1])

    def test_other_store_cannot_preview_even_with_id_in_session(self):
        version = self.store_version(status=ThemeVersion.STATUS_APPROVED)
        self.setup_other_subscription()
        b_staff = fake_user(880001, PERM_UPLOAD, PERM_PUBLISH)
        with as_store(self.other):
            session = SessionStore()
            session[PREVIEW] = version.pk
            with self.assertLogs('primzel.audit') as logs:
                self.assertIsNone(resolve(make_request(b_staff, session)))
            self.assertNotIn(PREVIEW, session)
            denied = audit_lines(logs, 'preview_denied')
            self.assertEqual(len(denied), 1)
            self.assertIn(f'target_id={version.pk}', denied[0])
            self.assertIn(f'tenant_schema={self.other.schema_name}', denied[0])
            session = SessionStore()
            with self.assertRaises(Http404), self.assertLogs('primzel.audit') as logs:
                services.start_preview(SimpleNamespace(user=b_staff, session=session), version)
            self.assertIn('action=preview_start', logs.output[-1])
            self.assertIn('result=denied', logs.output[-1])
            self.assertNotIn(PREVIEW, session)

    def test_rejected_and_archived_are_refused(self):
        for number, status in (('1.0.0', ThemeVersion.STATUS_REJECTED), ('1.1.0', ThemeVersion.STATUS_ARCHIVED)):
            with self.subTest(status):
                version = self.store_version(number, status)
                session = SessionStore()
                with self.assertRaises(NotAllowed), self.assertLogs('primzel.audit') as logs:
                    services.start_preview(SimpleNamespace(user=self.uploader, session=session), version)
                self.assertIn('result=denied', logs.output[-1])
                self.assertNotIn(PREVIEW, session)
                session[PREVIEW] = version.pk
                with self.assertLogs('primzel.audit') as logs:
                    self.assertIsNone(resolve(make_request(self.uploader, session)))
                self.assertNotIn(PREVIEW, session)
                self.assertEqual(len(audit_lines(logs, 'preview_denied')), 1)

    def test_preview_rechecked_on_every_request(self):
        version = self.store_version()
        session = SessionStore()
        with self.assertLogs('primzel.audit'):
            services.start_preview(SimpleNamespace(user=self.uploader, session=session), version)
        self.assertEqual(resolve(make_request(self.uploader, session)).pk, version.pk)
        ThemeVersion.objects.filter(pk=version.pk).update(status=ThemeVersion.STATUS_ARCHIVED)
        with self.assertLogs('primzel.audit'):
            self.assertIsNone(resolve(make_request(self.uploader, session)))
        self.assertNotIn(PREVIEW, session)

    def test_platform_preview_rules_unchanged(self):
        session = SessionStore()
        plain = store_user('acme-test-plain')
        with self.assertLogs('primzel.audit'):
            services.start_preview(SimpleNamespace(user=plain, session=session), self.v1)
        request = make_request(plain, session)
        self.assertEqual(resolve(request).pk, self.v1.pk)
        self.assertFalse(request.theme_preview_runs_js)


class PreviewRunsJsTests(StoreResolverTestCase):
    def test_uploader_only(self):
        version = self.store_version()
        self.assertEqual(version.uploaded_by_id, self.uploader.pk)
        self.assertTrue(preview_runs_js(make_request(self.uploader), version))
        self.assertFalse(preview_runs_js(make_request(self.publisher), version))
        self.assertFalse(preview_runs_js(make_request(store_user('acme-test-other', PERM_UPLOAD)), version))
        self.assertFalse(preview_runs_js(make_request(AnonymousUser()), version))
        self.assertFalse(preview_runs_js(make_request(self.uploader), self.v1))
        self.assertFalse(preview_runs_js(make_request(self.uploader), None))

    def test_never_for_another_stores_version(self):
        version = self.store_version()
        same_pk_user = fake_user(self.uploader.pk, PERM_UPLOAD)
        with as_store(self.other):
            self.assertFalse(preview_runs_js(make_request(same_pk_user), version))

    def test_shopper_request_defaults_to_false(self):
        request = make_request()
        resolve(request)
        self.assertFalse(request.theme_preview_runs_js)
        self.assertFalse(request.theme_review_sandbox)


@contextmanager
def unavailable(*versions, substitute=None):
    """ensure() raises ThemeUnavailable for `versions`; `substitute` maps other version pks to a folder to return."""
    cache = get_cache()
    real = cache.ensure
    failing = {v.pk for v in versions}
    substitute = substitute or {}

    def fake(theme_version):
        if theme_version.pk in failing:
            raise ThemeUnavailable('ACME-TEST unavailable')
        if theme_version.pk in substitute:
            return substitute[theme_version.pk]
        return real(theme_version)

    with mock.patch.object(cache, 'ensure', side_effect=fake) as patched:
        yield patched


class FallbackTests(StoreResolverTestCase):
    def setUp(self):
        super().setUp()
        self.live = self.store_version(status=ThemeVersion.STATUS_APPROVED)
        self.pin = TenantThemePin.objects.create(tenant=self.tenant, version=self.live, previous_version=self.v1)

    def test_missing_store_package_falls_back_to_previous_pin(self):
        with unavailable(self.live), self.assertLogs('primzel.audit') as logs, \
                self.assertLogs('apps.themes.loader', 'WARNING') as warnings:
            html = self.render_in_request('acme_test/hello.html', times=3)
        self.assertEqual(html, 'ACME-TEST one')
        fallback = audit_lines(logs, 'cache_fallback')
        self.assertEqual(len(fallback), 1)  # once per request, however many templates load
        self.assertIn('result=error', fallback[0])
        self.assertIn('reason=ThemeUnavailable', fallback[0])
        self.assertIn(f'to_version={self.v1.version}', fallback[0])
        self.assertIn(str(self.live.pk), warnings.output[0])
        self.assertIn(connection.schema_name, warnings.output[0])
        self.assertNotIn(self.live.theme.name, warnings.output[0])

    def test_theme_static_follows_the_fallback(self):
        seen = []

        def view(request):
            render_to_string('acme_test/hello.html')
            seen.append(Template('{% load theme_tags %}{% theme_static "css/x.css" %}').render(Context()))
            return 'response'

        with unavailable(self.live), self.assertLogs('primzel.audit'), self.assertLogs('apps.themes.loader'):
            ActiveThemeMiddleware(view)(make_request())
        self.assertEqual(seen, [f'/theme-assets/{self.v1.theme.name}/{self.v1.version}/css/x.css'])

    def test_previous_unavailable_too_renders_platform_templates(self):
        with unavailable(self.live, self.v1), self.assertLogs('primzel.audit') as logs, \
                self.assertLogs('apps.themes.loader', 'WARNING'):
            self.assertIn('django/contrib/admin', self.origin_in_request('registration/logged_out.html'))
            with self.assertRaises(TemplateDoesNotExist):
                self.render_in_request('acme_test/hello.html')
        self.assertIn('to_theme=-', audit_lines(logs, 'cache_fallback')[0])

    def test_no_previous_renders_platform_templates(self):
        TenantThemePin.objects.filter(pk=self.pin.pk).update(previous_version=None)
        with unavailable(self.live), self.assertLogs('primzel.audit'), self.assertLogs('apps.themes.loader'):
            self.assertIn('django/contrib/admin', self.origin_in_request('registration/logged_out.html'))

    def test_previous_that_is_another_stores_theme_is_never_used(self):
        foreign_theme = Theme.objects.create(name=f's{self.other.pk}-acme-test-foreign', display_name='ACME-TEST',
                                             tier=Theme.TIER_STORE, owner_tenant=self.other)
        foreign = ThemeVersion.objects.create(theme=foreign_theme, version='1.0.0', manifest={}, sha256='0' * 64,
                                              key_id='acme-test-key-store', status=ThemeVersion.STATUS_APPROVED)
        TenantThemeAllowance.objects.create(tenant=self.tenant, theme=foreign_theme)  # a corrupted allowance
        TenantThemePin.objects.filter(pk=self.pin.pk).update(previous_version=foreign)
        # If the foreign version were accepted it would render (its "folder" is v1's): the rules must refuse it.
        folder = get_cache().ensure(self.v1)
        with unavailable(self.live, substitute={foreign.pk: folder}), self.assertLogs('primzel.audit'), \
                self.assertLogs('apps.themes.loader'):
            with self.assertRaises(TemplateDoesNotExist):
                self.render_in_request('acme_test/hello.html')

    def test_previous_that_is_not_approved_or_allowed_is_never_used(self):
        for change in ('revoked', 'disallowed'):
            with self.subTest(change):
                if change == 'revoked':
                    ThemeVersion.objects.filter(pk=self.v1.pk).update(status=ThemeVersion.STATUS_REVOKED)
                else:
                    ThemeVersion.objects.filter(pk=self.v1.pk).update(status=ThemeVersion.STATUS_APPROVED)
                    TenantThemeAllowance.objects.filter(tenant=self.tenant, theme=self.v1.theme).delete()
                with unavailable(self.live), self.assertLogs('primzel.audit'), self.assertLogs('apps.themes.loader'):
                    with self.assertRaises(TemplateDoesNotExist):
                        self.render_in_request('acme_test/hello.html')

    def test_unavailable_store_preview_falls_back_to_the_live_pin(self):
        TenantThemePin.objects.filter(pk=self.pin.pk).update(version=self.v1, previous_version=None)
        preview = self.store_version('1.1.0')
        session = SessionStore()
        session[PREVIEW] = preview.pk
        with unavailable(preview), self.assertLogs('primzel.audit'), self.assertLogs('apps.themes.loader'):
            html = self.render_in_request('acme_test/hello.html', make_request(self.uploader, session))
        self.assertEqual(html, 'ACME-TEST one')

    def test_platform_tier_missing_package_still_raises(self):
        TenantThemePin.objects.filter(pk=self.pin.pk).update(version=self.v1, previous_version=self.live)
        with unavailable(self.v1), self.assertRaises(ThemeUnavailable):
            self.render_in_request('acme_test/hello.html')

    def test_warm_pinned_render_adds_no_queries(self):
        self.render_in_request(CARD)  # warm the cache
        shopper = make_request()
        # Baseline: what a request did before store previews and sandbox existed: read the pin, render.
        with CaptureQueriesContext(connection) as baseline:
            token = resolver._active.set(pinned_theme(self.tenant))
            try:
                render_to_string(CARD)
            finally:
                resolver._active.reset(token)
        with self.assertNumQueries(len(baseline.captured_queries)):
            self.render_in_request(CARD, shopper)
        with self.assertNumQueries(len(baseline.captured_queries)):  # staff, no preview
            self.render_in_request(CARD, make_request(self.uploader))
        with override_settings(THEME_REVIEW_SANDBOX_SCHEMA=connection.schema_name), \
                self.assertNumQueries(len(baseline.captured_queries)):  # shopper on the sandbox, no token
            self.render_in_request(CARD, make_request())


class ReviewSandboxTests(StoreResolverTestCase):
    def setUp(self):
        super().setUp()
        self.submitted = self.store_version(status=ThemeVersion.STATUS_SUBMITTED)

    def sandbox_resolve(self, request):
        with override_settings(THEME_REVIEW_SANDBOX_SCHEMA=SANDBOX), as_store(self.other):
            return resolve(request)

    def assert_refused(self, request, on_sandbox=True):
        with self.assertLogs('primzel.audit') as logs:
            result = self.sandbox_resolve(request) if on_sandbox else resolve(request)
        self.assertIsNone(result)
        self.assertFalse(request.theme_review_sandbox)
        denied = audit_lines(logs, 'review_sandbox_denied')
        self.assertEqual(len(denied), 1)
        token = request.GET.get('theme_review')
        for line in logs.output:
            if token:
                self.assertNotIn(token, line)
        return denied[0]

    def test_accepted_on_the_sandbox_schema_and_kept_in_the_session(self):
        session = SessionStore()
        request = make_request(session=session, get={'theme_review': review_token(self.submitted.pk)})
        with self.assertLogs('primzel.audit') as logs:
            self.assertEqual(self.sandbox_resolve(request).pk, self.submitted.pk)
        self.assertNotIn(review_token(self.submitted.pk), '\n'.join(logs.output))
        self.assertTrue(request.theme_review_sandbox)
        self.assertFalse(request.theme_preview_runs_js)
        follow_up = make_request(session=session)  # navigation inside the sandbox: no token in the URL
        self.assertEqual(self.sandbox_resolve(follow_up).pk, self.submitted.pk)
        self.assertTrue(follow_up.theme_review_sandbox)

    def test_never_runs_js_even_for_the_uploader(self):
        request = make_request(self.uploader, get={'theme_review': review_token(self.submitted.pk)})
        with self.assertLogs('primzel.audit'):
            self.assertEqual(self.sandbox_resolve(request).pk, self.submitted.pk)
        self.assertFalse(request.theme_preview_runs_js)

    def test_approved_accepted(self):
        approved = self.store_version('1.1.0', ThemeVersion.STATUS_APPROVED)
        request = make_request(get={'theme_review': review_token(approved.pk)})
        with self.assertLogs('primzel.audit'):
            self.assertEqual(self.sandbox_resolve(request).pk, approved.pk)

    def test_refused_on_any_other_schema(self):
        request = make_request(get={'theme_review': review_token(self.submitted.pk)})
        with override_settings(THEME_REVIEW_SANDBOX_SCHEMA=SANDBOX):
            line = self.assert_refused(request, on_sandbox=False)
        self.assertIn(f'tenant_schema={self.tenant.schema_name}', line)

    def test_refused_after_15_minutes(self):
        signed_at = int(time.time())  # signatures carry whole seconds
        with mock.patch('time.time', return_value=signed_at):
            token = review_token(self.submitted.pk)
        with mock.patch('time.time', return_value=signed_at + 901):
            self.assert_refused(make_request(get={'theme_review': token}))
        for age in (899, 900):  # inclusive at 900 s, like the session
            with mock.patch('time.time', return_value=signed_at + age), self.assertLogs('primzel.audit'):
                self.assertEqual(self.sandbox_resolve(make_request(get={'theme_review': token})).pk,
                                 self.submitted.pk)

    def test_session_expires_15_minutes_after_signing(self):
        signed_at = int(time.time())  # signatures carry whole seconds
        with mock.patch('time.time', return_value=signed_at):
            token = review_token(self.submitted.pk)
        session = SessionStore()
        with mock.patch('time.time', return_value=signed_at + 600), self.assertLogs('primzel.audit'):
            self.sandbox_resolve(make_request(session=session, get={'theme_review': token}))
        for age in (899, 900):
            with mock.patch('time.time', return_value=signed_at + age):
                self.assertEqual(self.sandbox_resolve(make_request(session=session)).pk, self.submitted.pk)
        with mock.patch('time.time', return_value=signed_at + 901):
            self.assert_refused(make_request(session=session))
        self.assertNotIn(resolver.REVIEW_SESSION_KEY, session)

    def test_refused_for_installed_and_platform_versions(self):
        installed = self.store_version('1.1.0')
        for version in (installed, self.v1):
            with self.subTest(version.theme.tier):
                self.assert_refused(make_request(get={'theme_review': review_token(version.pk)}))

    def test_refused_when_tampered(self):
        token = review_token(self.submitted.pk)
        other_token = review_token(self.v1.pk)
        forged = other_token.split(':')[0] + ':' + ':'.join(token.split(':')[1:])
        for bad in (token[:-1] + ('A' if token[-1] != 'A' else 'B'), forged, 'ACME-TEST-not-a-token',
                    TimestampSigner(salt='acme-test-other').sign_object({'v': self.submitted.pk})):
            for on_sandbox in (True, False):
                with self.subTest(bad=bad[:12], on_sandbox=on_sandbox), override_settings(
                        THEME_REVIEW_SANDBOX_SCHEMA=SANDBOX), self.assertNoLogs('primzel.audit'), \
                        self.assertLogs('apps.themes.resolver', 'DEBUG') as debug:
                    request = make_request(get={'theme_review': bad})
                    self.assertIsNone(self.sandbox_resolve(request) if on_sandbox else resolve(request))
                    self.assertFalse(request.theme_review_sandbox)
                self.assertNotIn(bad, '\n'.join(debug.output))

    def test_refused_after_the_version_is_rejected(self):
        session = SessionStore()
        with self.assertLogs('primzel.audit'):
            self.sandbox_resolve(make_request(session=session, get={'theme_review': review_token(self.submitted.pk)}))
        with schema_context('public'), self.assertLogs('primzel.audit'):
            store_services.reject(self.submitted, 'ACME-TEST note', user=platform_superuser())
        self.assert_refused(make_request(session=session))
        self.assertNotIn(resolver.REVIEW_SESSION_KEY, session)
        self.assert_refused(make_request(get={'theme_review': review_token(self.submitted.pk)}))


class SandboxUrlTests(StoreResolverTestCase):
    def test_reviewer_gets_a_signed_sandbox_url(self):
        version = self.store_version(status=ThemeVersion.STATUS_SUBMITTED)
        domain = self.tenant.get_primary_domain().domain
        with override_settings(THEME_REVIEW_SANDBOX_SCHEMA=self.tenant.schema_name), schema_context('public'), \
                self.assertLogs('primzel.audit') as logs:
            url = services.sandbox_preview_url(version, user=platform_superuser())
        parts = urlsplit(url)
        self.assertEqual((parts.scheme, parts.netloc, parts.path), ('https', domain, '/'))
        token = parse_qs(parts.query)['theme_review'][0]
        self.assertEqual(TimestampSigner(salt='themes.review').unsign_object(token, max_age=900),
                         {'v': version.pk})
        self.assertIn('action=review_sandbox_url', logs.output[-1])
        self.assertIn(f'target_id={version.pk}', logs.output[-1])
        self.assertNotIn(token, logs.output[-1])

    def test_needs_a_platform_reviewer_on_the_public_schema(self):
        version = self.store_version(status=ThemeVersion.STATUS_SUBMITTED)
        with override_settings(THEME_REVIEW_SANDBOX_SCHEMA=self.tenant.schema_name):
            for user, public in ((store_user('acme-test-super', superuser=True), False), (platform_superuser(), False),
                                 (fake_user(770001), True), (None, True)):
                with self.subTest(user=getattr(user, 'pk', None), public=public):
                    context = schema_context('public') if public else as_store(self.tenant)
                    with context, self.assertRaises(PermissionDenied), self.assertLogs('primzel.audit') as logs:
                        services.sandbox_preview_url(version, user=user)
                    self.assertIn('result=denied', logs.output[-1])

    def test_only_for_submitted_or_approved_store_versions(self):
        installed = self.store_version()
        with override_settings(THEME_REVIEW_SANDBOX_SCHEMA=self.tenant.schema_name), schema_context('public'):
            for version in (installed, self.v1):
                with self.subTest(version.theme.tier), self.assertRaises(NotAllowed), \
                        self.assertLogs('primzel.audit'):
                    services.sandbox_preview_url(version, user=platform_superuser())

    def test_missing_sandbox_store_is_improperly_configured(self):
        version = self.store_version(status=ThemeVersion.STATUS_SUBMITTED)
        for schema in ('acme_test_no_such_store', SANDBOX):  # no tenant; a tenant without a primary domain
            with self.subTest(schema), override_settings(THEME_REVIEW_SANDBOX_SCHEMA=schema), \
                    schema_context('public'), self.assertRaises(ImproperlyConfigured), \
                    self.assertLogs('primzel.audit'):
                services.sandbox_preview_url(version, user=platform_superuser())

    def test_system_check_warns_when_sandbox_is_public(self):
        with override_settings(THEME_REVIEW_SANDBOX_SCHEMA='acme_test_sandbox'):
            self.assertEqual(check_review_sandbox_schema(), [])
        with override_settings(THEME_REVIEW_SANDBOX_SCHEMA=get_public_schema_name()):
            self.assertEqual([w.id for w in check_review_sandbox_schema()], ['themes.W004'])


class StalePreviewKeyTests(StoreResolverTestCase):
    def test_non_staff_request_drops_a_stale_preview_key(self):
        version = self.store_version()
        for user in (AnonymousUser(), store_user('acme-test-customer', PERM_UPLOAD, staff=False)):
            with self.subTest(user=str(user)):
                session = SessionStore()
                session[PREVIEW] = version.pk
                with self.assertNoLogs('primzel.audit'):
                    self.assertIsNone(resolve(make_request(user, session)))
                self.assertNotIn(PREVIEW, session)


class OutsideRequestFallbackTests(StoreResolverTestCase):
    def test_fallback_outside_a_request_is_remembered_briefly(self):
        live = self.store_version(status=ThemeVersion.STATUS_APPROVED)
        TenantThemePin.objects.create(tenant=self.tenant, version=live, previous_version=self.v1)
        with unavailable(live) as ensure, self.assertLogs('primzel.audit') as logs, \
                self.assertLogs('apps.themes.loader', 'WARNING') as warnings:
            for _ in range(3):  # e.g. one email rendering several templates, outside any request
                self.assertEqual(render_to_string('acme_test/hello.html'), 'ACME-TEST one')
        self.assertEqual(len(audit_lines(logs, 'cache_fallback')), 1)
        self.assertEqual(len(warnings.output), 1)
        self.assertEqual([c.args[0].pk for c in ensure.call_args_list].count(live.pk), 1)


class ServedVersionContractTests(StoreResolverTestCase):
    """A full request through the test client: the CSP (Task 11) reads these attributes after ActiveThemeMiddleware."""

    def setUp(self):
        super().setUp()
        use_plain_storages(self)
        self.client = TenantClient(self.tenant)
        self.url = reverse('catalogue:index')

    def assert_served(self, response, version, tier):
        request = response.wsgi_request
        self.assertEqual(request.theme_served_version_id, version.pk if version else None)
        self.assertEqual(request.theme_served_tier, tier)

    def test_pinned_store_theme(self):
        live = self.store_version(status=ThemeVersion.STATUS_APPROVED)
        TenantThemePin.objects.create(tenant=self.tenant, version=live)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assert_served(response, live, Theme.TIER_STORE)
        self.assertIsNone(response.wsgi_request.theme_preview_js_version_id)
        self.assertNotIn('no-store', response.get('Cache-Control', ''))

    def test_fallback_to_platform_templates(self):
        live = self.store_version(status=ThemeVersion.STATUS_APPROVED)
        TenantThemePin.objects.create(tenant=self.tenant, version=live)
        with unavailable(live), self.assertLogs('primzel.audit'), self.assertLogs('apps.themes.loader'):
            response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assert_served(response, None, None)

    def start_preview(self, version, user):
        self.client.force_login(user)
        with self.assertLogs('primzel.audit'):
            self.client.post(reverse('dashboard:themes:chooser'), {'action': 'preview', 'version_id': version.pk})
        self.assertEqual(self.client.session[PREVIEW], version.pk)

    def test_preview_is_bound_to_the_served_version_and_not_cached(self):
        TenantThemePin.objects.create(tenant=self.tenant, version=self.v1)
        preview = self.store_version()
        self.start_preview(preview, self.uploader)
        response = self.client.get(self.url)
        self.assert_served(response, preview, Theme.TIER_STORE)
        self.assertTrue(response.wsgi_request.theme_preview_runs_js)
        self.assertEqual(response.wsgi_request.theme_preview_js_version_id, preview.pk)
        self.assertIn('no-store', response['Cache-Control'])

    def test_missing_preview_package_unbinds_js(self):
        TenantThemePin.objects.create(tenant=self.tenant, version=self.v1)
        preview = self.store_version()
        self.start_preview(preview, self.uploader)
        with unavailable(preview), self.assertLogs('primzel.audit'), self.assertLogs('apps.themes.loader'):
            response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        request = response.wsgi_request
        self.assert_served(response, self.v1, Theme.TIER_PLATFORM)
        self.assertEqual(request.theme_preview_js_version_id, preview.pk)
        self.assertNotEqual(request.theme_preview_js_version_id, request.theme_served_version_id)

    def test_publisher_preview_has_no_js_binding(self):
        preview = self.store_version()
        self.start_preview(preview, self.publisher)
        response = self.client.get(self.url)
        self.assertFalse(response.wsgi_request.theme_preview_runs_js)
        self.assertIsNone(response.wsgi_request.theme_preview_js_version_id)

    def test_sandbox(self):
        submitted = self.store_version(status=ThemeVersion.STATUS_SUBMITTED)
        with override_settings(THEME_REVIEW_SANDBOX_SCHEMA=self.tenant.schema_name), \
                self.assertLogs('primzel.audit'):
            response = self.client.get(self.url, {'theme_review': review_token(submitted.pk)})
        self.assertEqual(response.status_code, 200)
        self.assert_served(response, submitted, Theme.TIER_STORE)
        self.assertTrue(response.wsgi_request.theme_review_sandbox)
        self.assertIsNone(response.wsgi_request.theme_preview_js_version_id)
        self.assertIn('no-store', response['Cache-Control'])

    def test_sandbox_never_falls_back(self):
        submitted = self.store_version(status=ThemeVersion.STATUS_SUBMITTED)
        TenantThemePin.objects.create(tenant=self.tenant, version=self.v1)
        with override_settings(THEME_REVIEW_SANDBOX_SCHEMA=self.tenant.schema_name), unavailable(submitted), \
                self.assertLogs('primzel.audit') as logs:
            response = self.client.get(self.url, {'theme_review': review_token(submitted.pk)})
        self.assertEqual(response.status_code, 503)
        self.assertIn(b'This theme version could not be loaded for review', response.content)
        self.assertNotIn(b'ACME-TEST one', response.content)
        self.assertEqual(audit_lines(logs, 'cache_fallback'), [])
        self.assertIn('no-store', response['Cache-Control'])
        self.assertEqual(response.wsgi_request.theme_served_version_id, None)

    def test_sandbox_never_falls_back_in_the_middleware_alone(self):
        submitted = self.store_version(status=ThemeVersion.STATUS_SUBMITTED)
        TenantThemePin.objects.create(tenant=self.tenant, version=self.v1)
        request = make_request(get={'theme_review': review_token(submitted.pk)})
        with override_settings(THEME_REVIEW_SANDBOX_SCHEMA=self.tenant.schema_name), unavailable(submitted), \
                self.assertLogs('primzel.audit'):
            response = ActiveThemeMiddleware(lambda req: render_to_string('acme_test/hello.html'))(request)
        self.assertEqual(response.status_code, 503)

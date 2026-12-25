"""Final review, Critical 2: store-tier assets are published only on platform approval, unreviewed files are served
only to their uploader and the reviewer, store packages never hold SVG, and a store-tier page admits only the served
version's own asset prefix (SI-3, SI-10, SC-7, SC-18, AC-4, CM-7). Regression tests from final_probe2.py.
All data is obviously fake (ACME-TEST)."""
import shutil
import tempfile
from pathlib import Path
from unittest import mock

from django.test import SimpleTestCase, override_settings
from django.urls import reverse
from django_tenants.test.client import TenantClient
from django_tenants.utils import schema_context

from apps.dashboard.integrations.tests.test_csp import directives
from apps.themes import services, store_services
from apps.themes.errors import NotAllowed, PackageInvalid
from apps.themes.models import TenantThemePin, ThemeVersion
from apps.themes.store_validate import validate_store_package
from apps.themes.testing import platform_superuser
from apps.themes.tests import test_store_services
from apps.themes.tests.test_store_resolver import PREVIEW, StoreResolverTestCase, review_token
from apps.themes.tests.test_views import use_plain_storages

SVG_PROBES = {
    'ns_prefix_script': b'<svg xmlns="http://www.w3.org/2000/svg" xmlns:x="http://www.w3.org/2000/svg">'
                        b'<x:script>void 0</x:script></svg>',
    'entity_js_href': b'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xl="http://www.w3.org/1999/xlink">'
                      b'<a xl:href="java&#115;cript:void(0)"><text>x</text></a></svg>',
    'srcdoc': b'<svg xmlns="http://www.w3.org/2000/svg"><foreignObject><iframe xmlns="http://www.w3.org/1999/xhtml" '
              b'srcdoc="&lt;script&gt;void 0&lt;/script&gt;"></iframe></foreignObject></svg>',
    'harmless': b'<svg xmlns="http://www.w3.org/2000/svg"><rect width="1" height="1"/></svg>',
}
JS = 'js/acme-test.js'


class StoreSvgLintTests(SimpleTestCase):
    def test_probe_svgs_are_refused_in_store_packages(self):
        manifest = {'name': 'acme-test-svg', 'version': '1.0.0', 'tier': 'store'}
        for label, data in SVG_PROBES.items():
            with self.subTest(label):
                errors = validate_store_package(manifest, {'static/img/acme-test.svg': data})
                self.assertEqual({(e.path, e.rule) for e in errors}, {('static/img/acme-test.svg', 'svg')})


class StoreAssetLifecycleTests(StoreResolverTestCase):
    def setUp(self):
        super().setUp()
        self.asset_root = Path(tempfile.mkdtemp(prefix='acme-test-assets-'))
        self.addCleanup(shutil.rmtree, self.asset_root, True)
        target = override_settings(THEME_ASSET_TARGET='file://' + str(self.asset_root))
        target.enable()
        self.addCleanup(target.disable)

    def published(self, version):
        return (self.asset_root / version.theme.name / version.version).exists()

    def test_upload_and_submit_publish_nothing_approval_publishes(self):
        version = self.store_version(status=ThemeVersion.STATUS_SUBMITTED)
        self.assertFalse(self.published(version))
        with schema_context('public'), self.captureOnCommitCallbacks(execute=True), self.assertLogs('primzel.audit'):
            store_services.approve_store(version, user=platform_superuser())
        self.assertTrue(self.published(version))
        self.assertTrue((self.asset_root / version.theme.name / version.version / JS).is_file())

    def test_revoke_removes_published_assets(self):
        version = self.store_version(status=ThemeVersion.STATUS_SUBMITTED)
        with schema_context('public'), self.captureOnCommitCallbacks(execute=True), self.assertLogs('primzel.audit'):
            store_services.approve_store(version, user=platform_superuser())
        self.assertTrue(self.published(version))
        with schema_context('public'), self.assertLogs('primzel.audit') as logs:
            services.revoke(version, user=platform_superuser())
        self.assertFalse(self.published(version))
        self.assertTrue(any('action=unpublish_assets' in line and 'reason=revoked' in line for line in logs.output))

    def test_reject_leaves_nothing_published(self):
        version = self.store_version(status=ThemeVersion.STATUS_SUBMITTED)
        (self.asset_root / version.theme.name / version.version).mkdir(parents=True)  # published by an old release
        with schema_context('public'), self.assertLogs('primzel.audit'):
            store_services.reject(version, 'ACME-TEST note', user=platform_superuser())
        self.assertFalse(self.published(version))

    def test_publish_assets_refuses_unapproved_store_versions_and_svg(self):
        version = self.store_version()
        with self.assertRaises(NotAllowed):
            services.publish_assets(version)
        self.assertFalse(self.published(version))
        approved = self.store_version('1.1.0', ThemeVersion.STATUS_APPROVED)
        svg = Path(services.get_cache().ensure(approved)) / 'static' / 'acme-test.svg'
        svg.write_bytes(SVG_PROBES['harmless'])
        self.addCleanup(svg.unlink)
        shutil.rmtree(self.asset_root / approved.theme.name, ignore_errors=True)
        with self.assertRaises(PackageInvalid):
            services.publish_assets(approved)


class PreviewAssetViewTests(StoreResolverTestCase):
    def setUp(self):
        super().setUp()
        use_plain_storages(self)
        self.client = TenantClient(self.tenant)

    def preview_as(self, user, version):
        self.client.force_login(user)
        session = self.client.session
        session[PREVIEW] = version.pk
        session.save()

    def url(self, version, path=JS):
        return reverse('theme-preview-asset', kwargs={'version_id': version.pk, 'path': path})

    def test_uploader_gets_their_unreviewed_file_with_safe_headers(self):
        version = self.store_version()
        self.preview_as(self.uploader, version)
        response = self.client.get(self.url(version))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['X-Content-Type-Options'], 'nosniff')
        self.assertTrue({'private', 'no-store'} <= {part.strip() for part in response['Cache-Control'].split(',')})
        self.assertEqual(response['X-Frame-Options'], 'DENY')
        self.assertNotIn('Content-Security-Policy', response)  # a script: the header would not matter

    def test_non_script_files_are_sandboxed_documents(self):
        version = self.store_version()
        self.preview_as(self.uploader, version)
        response = self.client.get(self.url(version, 'css/acme-test.css'))
        self.assertEqual(response.status_code, 200)
        with mock.patch('apps.themes.views.serve') as serve:
            from django.http import HttpResponse
            serve.return_value = HttpResponse(b'ACME-TEST', content_type='text/html')
            response = self.client.get(self.url(version, 'img/acme-test.png'))
        self.assertEqual(response['Content-Security-Policy'], "sandbox; default-src 'none'")

    def test_publisher_shopper_and_other_versions_get_404(self):
        version = self.store_version()
        other = self.store_version('1.1.0')
        self.preview_as(self.publisher, version)  # may preview, but never gets the unreviewed files
        self.assertEqual(self.client.get(self.url(version)).status_code, 404)
        self.client.logout()
        self.assertEqual(self.client.get(self.url(version)).status_code, 404)
        self.preview_as(self.uploader, version)
        self.assertEqual(self.client.get(self.url(other)).status_code, 404)  # not the version being previewed
        self.assertEqual(self.client.get(self.url(version, 'img/acme-test.svg')).status_code, 404)

    def test_sandbox_reviewer_gets_the_files_of_the_version_under_review(self):
        submitted = self.store_version(status=ThemeVersion.STATUS_SUBMITTED)
        with override_settings(THEME_REVIEW_SANDBOX_SCHEMA=self.tenant.schema_name), self.assertLogs('primzel.audit'):
            self.client.get(reverse('catalogue:index'), {'theme_review': review_token(submitted.pk)})
            response = self.client.get(self.url(submitted))
        self.assertEqual(response.status_code, 200)

    def test_dev_asset_view_never_serves_unapproved_store_versions(self):
        version = self.store_version()
        url = '/theme-assets/{}/{}/{}'.format(version.theme.name, version.version, JS)
        with override_settings(THEME_SERVE_ASSETS=True):
            self.assertEqual(self.client.get(url).status_code, 404)

    def test_theme_static_points_unreviewed_versions_at_the_preview_view(self):
        from apps.themes.templatetags.theme_tags import theme_static
        version = self.store_version()
        with mock.patch('apps.themes.templatetags.theme_tags.active_theme', return_value=version):
            self.assertEqual(theme_static(JS), self.url(version))
        approved = self.store_version('1.1.0', ThemeVersion.STATUS_APPROVED)
        with mock.patch('apps.themes.templatetags.theme_tags.active_theme', return_value=approved):
            self.assertEqual(theme_static(JS), '/theme-assets/{}/1.1.0/{}'.format(approved.theme.name, JS))


class ServedVersionOnlyCspTests(StoreResolverTestCase):
    """A live v1.0.0 page admits /theme-assets/<name>/1.0.0/ only: never 'self', never another version."""

    def setUp(self):
        super().setUp()
        use_plain_storages(self)
        tags = test_store_services.FIXTURE_TAGS + ['theme_tags']
        with mock.patch.object(test_store_services, 'FIXTURE_TAGS', tags):
            self.live = self.store_version(status=ThemeVersion.STATUS_APPROVED)
        TenantThemePin.objects.create(tenant=self.tenant, version=self.live)
        self.client = TenantClient(self.tenant)

    def host(self):
        return self.tenant.get_primary_domain().domain

    def script_src(self, response):
        return directives(response['Content-Security-Policy'])['script-src']

    def test_shopper_page_admits_only_the_served_versions_prefix(self):
        newer = self.store_version('1.0.1')  # uploaded, never submitted
        response = self.client.get(reverse('catalogue:index'))
        script = self.script_src(response)
        self.assertNotIn("'self'", script)
        prefix = 'http://{}/theme-assets/{}/1.0.0/'.format(self.host(), self.live.theme.name)
        self.assertEqual([s for s in script if 'theme-' in s], [prefix])
        self.assertNotIn('/theme-assets/{}/1.0.1/'.format(newer.theme.name), ' '.join(script))
        self.assertNotIn("'self'", directives(response['Content-Security-Policy'])['style-src'])

    def test_uploader_preview_of_an_unreviewed_version_admits_its_preview_prefix_only(self):
        newer = self.store_version('1.0.1')
        self.client.force_login(self.uploader)
        session = self.client.session
        session[PREVIEW] = newer.pk
        session.save()
        script = self.script_src(self.client.get(reverse('catalogue:index')))
        self.assertEqual([s for s in script if 'theme-' in s],
                         ['http://{}/theme-preview-assets/{}/'.format(self.host(), newer.pk)])

    def test_publisher_preview_of_an_unreviewed_version_admits_no_theme_files(self):
        newer = self.store_version('1.0.1')
        self.client.force_login(self.publisher)
        session = self.client.session
        session[PREVIEW] = newer.pk
        session.save()
        response = self.client.get(reverse('catalogue:index'))
        policy = directives(response['Content-Security-Policy'])
        self.assertFalse([s for s in policy['script-src'] + policy['style-src'] if 'theme-' in s])


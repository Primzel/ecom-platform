"""Google Tag Manager is staff-controlled code: whoever controls the container can run any JavaScript. It needs the
custom scripts permission and entitlement, and it renders (and enters the CSP) on general pages only."""
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.template import Context
from django.test import RequestFactory, override_settings
from django.urls import resolve, reverse

from apps.dashboard.integrations import csp, services, zones
from apps.dashboard.integrations.models import Integration, IntegrationEvent
from apps.dashboard.integrations.tests.test_csp import directives
from apps.dashboard.integrations.tests.test_rendering import PAGE
from apps.dashboard.integrations.tests.test_views import NS, ViewTestCase
from apps.dashboard.integrations.tests.utils import TenantTestCase, grant, manager, set_feature
from apps.subscriptions.guards import FeatureDisabled

TEST_STORAGES = {'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
                 'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'}}
GTM = {'enabled': True, 'config': {'container_id': 'GTM-TEST01'}}
GTM_FORM = {'gtm-enabled': 'on', 'gtm-container_id': 'GTM-TEST01', 'gtm-version': ''}


def gtm_manager(username='acme-test-gtm-manager'):
    return grant(manager(username), 'manage_custom_scripts')


class GtmServiceTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        storages = override_settings(STORAGES=TEST_STORAGES)  # no collectstatic manifest in tests
        storages.enable()
        self.addCleanup(storages.disable)

    def test_manager_without_scripts_permission_is_denied_and_audited(self):
        with self.assertLogs('primzel.audit', 'INFO') as logs, self.assertRaises(PermissionDenied):
            services.save_integration('gtm', GTM, None, manager())
        self.assertFalse(Integration.objects.exists())
        event = IntegrationEvent.objects.get(action='denied')
        self.assertEqual(event.details, {'permission': 'integrations.manage_custom_scripts'})
        self.assertEqual(sum('integrations_audit action=denied' in line for line in logs.output), 1)

    def test_scripts_entitlement_off_denies_enabling_gtm(self):
        set_feature(self.tenant, 'integrations.custom_scripts', False)
        with self.assertRaises(FeatureDisabled):
            services.save_integration('gtm', GTM, None, gtm_manager())
        self.assertFalse(Integration.objects.exists())
        self.assertTrue(IntegrationEvent.objects.filter(
            action='denied', details__feature='integrations.custom_scripts').exists())

    def test_both_permissions_and_entitlements_allow_gtm(self):
        row = services.save_integration('gtm', GTM, None, gtm_manager())
        self.assertTrue(row.enabled)

    def test_other_providers_do_not_need_the_scripts_permission(self):
        set_feature(self.tenant, 'integrations.custom_scripts', False)
        self.assertTrue(services.save_integration('ga4', {'enabled': True, 'config': {'measurement_id': 'G-TEST0001'}},
                                                  None, manager()).enabled)

    def test_gtm_only_in_the_general_zone(self):
        services.save_integration('gtm', GTM, None, gtm_manager())
        general = services.active_tags(self.tenant, zones.GENERAL)
        self.assertEqual([p.key for p, _ in general.integrations], ['gtm'])
        self.assertEqual(services.active_tags(self.tenant, zones.CHECKOUT).integrations, ())

    def test_gtm_stops_rendering_when_the_scripts_entitlement_is_off(self):
        services.save_integration('gtm', GTM, None, gtm_manager())
        set_feature(self.tenant, 'integrations.custom_scripts', False)
        self.assertEqual(services.active_tags(self.tenant, zones.GENERAL).integrations, ())

    def test_page_render_and_csp(self):
        services.save_integration('gtm', GTM, None, gtm_manager())
        for name, zone, present in (('catalogue:index', zones.GENERAL, True),
                                    ('checkout:shipping-address', zones.CHECKOUT, False)):
            with self.subTest(zone=zone):
                path = reverse(name)
                request = RequestFactory().get(path)
                request.resolver_match = resolve(path)
                request.tenant, request.csp_nonce, request.session = self.tenant, 'acme-test-nonce', {}
                html = PAGE.render(Context({'request': request}))
                self.assertEqual('googletagmanager.com/gtm.js' in html, present)
                policy = directives(csp.build_policy('n', zone, request.integrations_tags))
                self.assertEqual('https://www.googletagmanager.com' in policy['frame-src'], present)
                self.assertEqual('https://www.googletagmanager.com' in policy['script-src'], present)


class GtmViewTests(ViewTestCase):
    def test_manager_without_scripts_permission_cannot_post_gtm(self):
        client = self.as_user(manager())
        with self.assertLogs('primzel.audit', 'INFO') as logs:
            response = client.post(reverse(NS + 'integration-update', args=('gtm',)), GTM_FORM)
        self.assertEqual(response.status_code, 403)
        self.assertFalse(Integration.objects.exists())
        self.assertEqual(sum('integrations_audit action=denied' in line for line in logs.output), 1)

    def test_scripts_entitlement_off_blocks_the_gtm_post(self):
        set_feature(self.tenant, 'integrations.custom_scripts', False)
        response = self.as_user(gtm_manager()).post(reverse(NS + 'integration-update', args=('gtm',)), GTM_FORM)
        self.assertEqual(response.status_code, 403)
        self.assertFalse(Integration.objects.exists())

    def test_with_both_the_gtm_post_saves(self):
        response = self.as_user(gtm_manager()).post(reverse(NS + 'integration-update', args=('gtm',)), GTM_FORM)
        self.assertEqual(response.status_code, 302)
        self.assertTrue(Integration.objects.get(provider='gtm').enabled)

    def test_catalog_page_locks_the_gtm_form_without_the_scripts_permission(self):
        body = self.as_user(manager()).get(reverse(NS + 'integration-list')).content.decode()
        self.assertIn('Requires the custom scripts permission', body)
        self.assertNotIn(reverse(NS + 'integration-update', args=('gtm',)), body)
        self.assertIn(reverse(NS + 'integration-update', args=('ga4',)), body)
        body = self.as_user(gtm_manager('acme-test-gtm-2')).get(reverse(NS + 'integration-list')).content.decode()
        self.assertIn(reverse(NS + 'integration-update', args=('gtm',)), body)
        self.assertIn('Requires the custom scripts permission', body)

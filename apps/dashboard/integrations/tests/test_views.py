from django.test import override_settings
from django.urls import reverse
from django_tenants.test.client import TenantClient

from apps.dashboard.integrations.models import ConsentSettings, CustomScript, Integration
from apps.dashboard.integrations.tests.utils import TenantTestCase, make_user, manager, scripter, set_feature
from apps.subscriptions.resolver import invalidate_tenant

NS = 'dashboard:integrations:'


class ViewTestCase(TenantTestCase):
    def setUp(self):
        super().setUp()
        # The deployed static storage needs a collectstatic manifest, which tests don't have.
        storages = override_settings(STORAGES={
            'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
            'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
        })
        storages.enable()
        self.addCleanup(storages.disable)
        # Entitlement overrides roll back with the test; their cached values do not.
        invalidate_tenant(self.tenant)
        self.addCleanup(invalidate_tenant, self.tenant)
        self.client = TenantClient(self.tenant)

    def as_user(self, user):
        self.client.force_login(user)
        return self.client


class AccessTests(ViewTestCase):
    def test_permissions_per_page(self):
        script = CustomScript.objects.create(name='ACME-TEST', code='1;')
        integration_pages = [reverse(NS + 'integration-list'), reverse(NS + 'consent')]
        script_pages = [reverse(NS + 'script-list'), reverse(NS + 'script-create'),
                        reverse(NS + 'script-update', args=(script.pk,)),
                        reverse(NS + 'script-delete', args=(script.pk,))]
        plain = self.as_user(make_user('acme-test-staff', staff=True))
        for url in integration_pages + script_pages + [reverse(NS + 'activity')]:
            with self.subTest(user='plain staff', url=url):
                self.assertIn(plain.get(url).status_code, (302, 403))
        client = self.as_user(manager())
        for url in integration_pages + [reverse(NS + 'activity')]:
            self.assertEqual(client.get(url).status_code, 200, url)
        for url in script_pages:
            self.assertIn(client.get(url).status_code, (302, 403), url)
        client = self.as_user(scripter())
        for url in script_pages + [reverse(NS + 'activity')]:
            self.assertEqual(client.get(url).status_code, 200, url)
        for url in integration_pages:
            self.assertIn(client.get(url).status_code, (302, 403), url)

    def test_entitlement_off_shows_upgrade_page(self):
        set_feature(self.tenant, 'integrations.custom_scripts', False)
        response = self.as_user(scripter()).get(reverse(NS + 'script-list'))
        self.assertEqual(response.status_code, 403)
        self.assertTemplateUsed(response, 'subscriptions/upgrade.html')


class IntegrationPageTests(ViewTestCase):
    def test_save_and_errors(self):
        client = self.as_user(manager())
        url = reverse(NS + 'integration-update', args=('ga4',))
        response = client.post(url, {'ga4-enabled': 'on', 'ga4-measurement_id': 'G-TEST0001', 'ga4-version': ''})
        self.assertRedirects(response, reverse(NS + 'integration-list'), fetch_redirect_response=False)
        self.assertEqual(Integration.objects.get(provider='ga4').config, {'measurement_id': 'G-TEST0001'})
        response = client.post(url, {'ga4-enabled': 'on', 'ga4-measurement_id': 'bad', 'ga4-version': '1'})
        self.assertEqual(response.status_code, 400)
        self.assertContains(response, 'not a valid', status_code=400)
        response = client.post(url, {'ga4-enabled': 'on', 'ga4-measurement_id': 'G-TEST0002', 'ga4-version': '7'})
        self.assertRedirects(response, reverse(NS + 'integration-list'), fetch_redirect_response=False)
        self.assertEqual(Integration.objects.get(provider='ga4').config, {'measurement_id': 'G-TEST0001'})

    def test_unknown_provider_is_404(self):
        response = self.as_user(manager()).post(reverse(NS + 'integration-update', args=('acme-test',)), {})
        self.assertEqual(response.status_code, 404)


class ScriptPageTests(ViewTestCase):
    def form(self, **overrides):
        data = {'name': 'ACME-TEST Script', 'placement': 'body_end', 'kind': 'inline', 'code': 'window.acme = 1;',
                'src_url': '', 'allowed_hosts': '', 'consent_category': 'analytics', 'enabled': 'on',
                'acknowledge': 'on', 'version': ''}
        data.update(overrides)
        return data

    def test_create_update_delete(self):
        client = self.as_user(scripter())
        response = client.post(reverse(NS + 'script-create'), self.form())
        self.assertRedirects(response, reverse(NS + 'script-list'), fetch_redirect_response=False)
        script = CustomScript.objects.get()
        response = client.post(reverse(NS + 'script-update', args=(script.pk,)),
                               self.form(name='ACME-TEST Renamed', version='1'))
        self.assertRedirects(response, reverse(NS + 'script-list'), fetch_redirect_response=False)
        response = client.post(reverse(NS + 'script-delete', args=(script.pk,)), {'version': '2'})
        self.assertRedirects(response, reverse(NS + 'script-list'), fetch_redirect_response=False)
        self.assertFalse(CustomScript.objects.exists())

    def test_without_acknowledgement_or_with_script_tag(self):
        client = self.as_user(scripter())
        response = client.post(reverse(NS + 'script-create'), self.form(acknowledge=''))
        self.assertEqual(response.status_code, 400)
        response = client.post(reverse(NS + 'script-create'), self.form(code='<script>alert(1)</script>'))
        self.assertContains(response, 'without &lt;script&gt; tags', status_code=400)
        self.assertFalse(CustomScript.objects.exists())


class ConsentPageTests(ViewTestCase):
    def test_save(self):
        client = self.as_user(manager())
        response = client.post(reverse(NS + 'consent'), {'banner_enabled': 'on', 'banner_text': 'ACME-TEST cookies',
                                                         'privacy_url': '/privacy/', 'version': ''})
        self.assertRedirects(response, reverse(NS + 'consent'), fetch_redirect_response=False)
        self.assertEqual(ConsentSettings.objects.get().privacy_url, '/privacy/')


class EscapingAndActivityTests(ViewTestCase):
    def test_script_code_is_escaped_and_activity_lists_changes(self):
        client = self.as_user(scripter())
        script = CustomScript.objects.create(name='ACME-TEST <b>x</b>', code='a < b && c;')
        response = client.get(reverse(NS + 'script-update', args=(script.pk,)))
        self.assertContains(response, 'a &lt; b &amp;&amp; c;')
        self.assertNotContains(response, '<b>x</b>')
        response = client.get(reverse(NS + 'script-list'))
        self.assertContains(response, 'ACME-TEST &lt;b&gt;x&lt;/b&gt;')
        client.post(reverse(NS + 'script-create'), ScriptPageTests.form(self))
        self.assertContains(client.get(reverse(NS + 'activity')), 'script_created')

    def test_missing_script_is_404(self):
        client = self.as_user(scripter())
        self.assertEqual(client.post(reverse(NS + 'script-update', args=(999999,)),
                                     ScriptPageTests.form(self)).status_code, 404)
        self.assertEqual(client.post(reverse(NS + 'script-delete', args=(999999,)), {}).status_code, 404)

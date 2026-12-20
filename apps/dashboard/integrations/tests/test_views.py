from django.test import override_settings
from django.urls import reverse
from django_tenants.test.client import TenantClient

from apps.dashboard.integrations.models import ConsentSettings, CustomScript, Integration, IntegrationEvent
from apps.dashboard.integrations.tests.utils import TenantTestCase, make_user, manager, scripter, set_feature
from apps.subscriptions.resolver import invalidate_tenant

NS = 'dashboard:integrations:'


def script_form(**overrides):
    data = {'name': 'ACME-TEST Script', 'placement': 'body_end', 'kind': 'inline', 'code': 'window.acme = 1;',
            'src_url': '', 'allowed_hosts': '', 'consent_category': 'analytics', 'enabled': 'on',
            'acknowledge': 'on', 'version': ''}
    data.update(overrides)
    return data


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
        return script_form(**overrides)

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
        client.post(reverse(NS + 'script-create'), script_form())
        self.assertContains(client.get(reverse(NS + 'activity')), 'script_created')

    def test_missing_script_is_404(self):
        client = self.as_user(scripter())
        self.assertEqual(client.post(reverse(NS + 'script-update', args=(999999,)),
                                     script_form()).status_code, 404)
        self.assertEqual(client.post(reverse(NS + 'script-delete', args=(999999,)), {}).status_code, 404)


class HelpTextTests(ViewTestCase):
    def test_form_labels_and_help_text_contain_no_markup(self):
        """Oscar renders label and help_text with |safe, so none may contain < > or &."""
        from apps.dashboard.integrations import catalog
        from apps.dashboard.integrations.forms import ConsentForm, CustomScriptForm, IntegrationForm
        forms = [CustomScriptForm(), ConsentForm()] + [IntegrationForm(p) for p in catalog.all_providers()]
        for form in forms:
            for name, field in form.fields.items():
                for text in (field.label, field.help_text):
                    with self.subTest(form=type(form).__name__, field=name):
                        self.assertFalse(set('<>&') & set(str(text or '')), text)

    def test_script_pages_render_no_script_element_from_the_form(self):
        script = CustomScript.objects.create(name='ACME-TEST', code='1;')
        client = self.as_user(scripter())
        reference = client.get(reverse(NS + 'script-list')).content.decode().lower().count('<script')
        for url in (reverse(NS + 'script-create'), reverse(NS + 'script-update', args=(script.pk,))):
            body = client.get(url).content.decode()
            self.assertEqual(body.lower().count('<script'), reference, url)
            self.assertIn('without script tags', body)


class DenialAuditTests(ViewTestCase):
    def denied(self, **filters):
        return IntegrationEvent.objects.filter(action='denied', **filters)

    def test_permission_denial_is_audited(self):
        client = self.as_user(manager())
        with self.assertLogs('primzel.audit', 'INFO') as logs:
            response = client.post(reverse(NS + 'script-create'), script_form())
        self.assertEqual(response.status_code, 403)
        self.assertFalse(CustomScript.objects.exists())
        event = self.denied(object_type='permission').get()
        self.assertEqual(event.details, {'permission': 'script-create'})
        self.assertEqual(sum('integrations_audit action=denied' in line for line in logs.output), 1)

    def test_anonymous_is_redirected_without_audit(self):
        response = self.client.get(reverse(NS + 'script-list'))
        self.assertEqual(response.status_code, 302)
        self.assertFalse(self.denied().exists())

    def test_entitlement_denial_is_audited(self):
        set_feature(self.tenant, 'integrations.catalog', False)
        with self.assertLogs('primzel.audit', 'INFO') as logs:
            response = self.as_user(manager()).get('/dashboard/integrations/')
        self.assertEqual(response.status_code, 403)
        self.assertTemplateUsed(response, 'subscriptions/upgrade.html')
        event = self.denied(object_type='feature').get()
        self.assertEqual(event.details, {'feature': 'integrations.catalog'})
        self.assertEqual(sum('integrations_audit action=denied' in line for line in logs.output), 1)

    def test_other_features_are_not_recorded(self):
        from apps.subscriptions.signals import feature_blocked
        feature_blocked.send(sender=None, request=type('R', (), {'user': manager()})(), feature='dashboard.banners')
        self.assertFalse(self.denied().exists())

    def test_cross_permission_posts_are_forbidden_and_change_nothing(self):
        script = CustomScript.objects.create(name='ACME-TEST', code='1;')
        client = self.as_user(manager())
        for url, data in ((reverse(NS + 'script-update', args=(script.pk,)), script_form(name='ACME-TEST X', version='1')),
                          (reverse(NS + 'script-delete', args=(script.pk,)), {'version': '1'})):
            self.assertEqual(client.post(url, data).status_code, 403, url)
        script.refresh_from_db()
        self.assertEqual((script.name, script.version), ('ACME-TEST', 1))
        client = self.as_user(scripter())
        self.assertEqual(client.post(reverse(NS + 'integration-update', args=('ga4',)),
                                     {'ga4-enabled': 'on', 'ga4-measurement_id': 'G-TEST0001'}).status_code, 403)
        self.assertEqual(client.post(reverse(NS + 'consent'), {'banner_enabled': 'on', 'banner_text': 'x'}).status_code,
                         403)
        self.assertFalse(Integration.objects.exists())
        self.assertFalse(ConsentSettings.objects.exists())

    def test_activity_rejects_post(self):
        self.assertEqual(self.as_user(manager()).post(reverse(NS + 'activity'), {}).status_code, 405)


class ActivityGatingTests(ViewTestCase):
    """The activity page needs either entitlement (and either permission)."""

    def test_open_with_either_entitlement(self):
        url = reverse(NS + 'activity')
        set_feature(self.tenant, 'integrations.catalog', False)
        self.assertEqual(self.as_user(scripter()).get(url).status_code, 200)
        self.assertEqual(self.as_user(manager()).get(url).status_code, 200)
        set_feature(self.tenant, 'integrations.catalog', True)
        set_feature(self.tenant, 'integrations.custom_scripts', False)
        self.assertEqual(self.as_user(scripter('acme-test-scripter-2')).get(url).status_code, 200)

    def test_both_entitlements_off_shows_the_upgrade_page_and_audits(self):
        set_feature(self.tenant, 'integrations.catalog', False)
        set_feature(self.tenant, 'integrations.custom_scripts', False)
        with self.assertLogs('primzel.audit', 'INFO') as logs:
            response = self.as_user(manager()).get(reverse(NS + 'activity'))
        self.assertEqual(response.status_code, 403)
        self.assertTemplateUsed(response, 'subscriptions/upgrade.html')
        self.assertEqual(IntegrationEvent.objects.filter(action='denied', object_type='feature').count(), 1)
        self.assertEqual(sum('integrations_audit action=denied' in line for line in logs.output), 1)

    def test_permission_is_still_required(self):
        response = self.as_user(make_user('acme-test-staff', staff=True)).get(reverse(NS + 'activity'))
        self.assertIn(response.status_code, (302, 403))

    def test_denial_rows_show_the_permission_or_feature(self):
        IntegrationEvent.objects.create(action='denied', object_type='permission',
                                        details={'permission': 'integrations.manage_custom_scripts'})
        IntegrationEvent.objects.create(action='denied', object_type='feature',
                                        details={'feature': 'integrations.custom_scripts'})
        body = self.as_user(manager()).get(reverse(NS + 'activity')).content.decode()
        self.assertIn('integrations.manage_custom_scripts', body)
        self.assertIn('integrations.custom_scripts', body)

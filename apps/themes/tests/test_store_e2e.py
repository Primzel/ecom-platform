"""A store theme from upload to rollback, through the real views (AC-3, AC-4, AC-6, SI-3). All data is obviously fake
(ACME-TEST).

Upload through the "My themes" dashboard view -> the Celery task runs eagerly and scans with a fake clamd (a real
zINSTREAM socket answering `stream: OK`) -> the staff preview shows the theme to the uploader only -> submit -> a
platform reviewer approves through the review admin on the public schema (as test_review_admin does) -> make live ->
every shopper sees it -> roll back -> the previous (platform) theme is back. The platform theme is the same fixture
installed under another name with another marker, so the storefront renders the same page with either.
"""
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.contrib.messages.storage.fallback import FallbackStorage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import RequestFactory, override_settings
from django.urls import resolve, reverse
from django_tenants.test.client import TenantClient

from apps.themes import services, tasks
from apps.themes.models import TenantThemePin, ThemeUploadJob, ThemeVersion
from apps.themes.tests import catalogue_theme as ct
from apps.themes.tests.test_scan import FakeClamd, replying
from apps.themes.tests.test_store_services import StoreServiceTestCase
from apps.themes.tests.test_views import use_plain_storages

MARKER = 'ACME-TEST-MARKER-END-TO-END'
PREVIOUS_MARKER = 'ACME-TEST-MARKER-PREVIOUS'
PREVIOUS_NAME = 'acme-test-catalogue-previous'
PLATFORM_HOST = 'platform.example.test'


def eager_celery(test):
    """Run .delay() inline for this test: the Celery app's config and the Django settings it is read from. The app reads
    its config lazily, on first access, so it is read (and the real values kept) before the settings are overridden:
    otherwise the overridden values would become the process-wide config for every later test."""
    conf = tasks.process_store_upload.app.conf
    previous = (conf.task_always_eager, conf.task_eager_propagates)
    setting = override_settings(CELERY_TASK_ALWAYS_EAGER=True, CELERY_TASK_EAGER_PROPAGATES=True)
    setting.enable()
    test.addCleanup(setting.disable)
    conf.task_always_eager, conf.task_eager_propagates = True, True

    def restore():
        conf.task_always_eager, conf.task_eager_propagates = previous
    test.addCleanup(restore)


class StoreThemeEndToEndTests(StoreServiceTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        source = ct.catalogue_source(PREVIOUS_MARKER, PREVIOUS_NAME)
        try:
            cls.previous = cls.install_theme(source, tenant=cls.tenant)
        finally:
            ct.remove_source(source)

    def setUp(self):
        super().setUp()
        use_plain_storages(self)
        eager_celery(self)
        clamd = FakeClamd(replying(b'stream: OK\0'))
        self.addCleanup(clamd.close)
        hosts = override_settings(THEME_CLAMD_ADDRESS=clamd.address, PLATFORM_ADMIN_HOSTS=[PLATFORM_HOST],
                                  ALLOWED_HOSTS=list(settings.ALLOWED_HOSTS) + [PLATFORM_HOST])
        hosts.enable()
        self.addCleanup(hosts.disable)
        self.clamd = clamd
        self.products = ct.make_products(3)
        # Before the store theme, the store runs a platform theme.
        services.pin(self.previous, user=self.publisher, lock_version=None)
        self.uploader_client = self.client_for(self.uploader)
        self.publisher_client = self.client_for(self.publisher)
        self.shopper = TenantClient(self.tenant)

    def client_for(self, user):
        client = TenantClient(self.tenant)
        client.force_login(user)
        return client

    # --- steps --------------------------------------------------------------------------------------------------

    def catalogue(self, client, served):
        response = client.get(reverse('catalogue:index'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.wsgi_request.theme_served_version_id, served.pk)
        self.assertContains(response, self.products[0].title)
        return response.content.decode()

    def action(self, client, version, name, **data):
        response = client.post(reverse('dashboard:store_themes:version_action', args=[version.pk, name]), data)
        self.assertEqual(response.status_code, 302, getattr(response, 'content', b'')[:500])
        return response

    def upload(self):
        package = SimpleUploadedFile('acme-test-catalogue.zip', ct.catalogue_zip(MARKER),
                                     content_type='application/zip')
        with self.captureOnCommitCallbacks(execute=True):  # the job is queued on commit; eager Celery runs it
            response = self.uploader_client.post(reverse('dashboard:store_themes:my_themes'), {'package': package},
                                                 HTTP_ACCEPT='application/json')
        self.assertEqual(response.status_code, 202, response.content)
        job_id = response.json()['job_id']
        status = self.uploader_client.get(reverse('dashboard:store_themes:job_status', args=[job_id]))
        self.assertEqual(status.json(), {'status': ThemeUploadJob.STATUS_SUCCEEDED, 'errors': []})
        job = ThemeUploadJob.objects.for_store(self.tenant).get(pk=job_id)
        return ThemeVersion.objects.for_store(self.tenant).get(theme=job.theme)

    def platform_approve(self, version):
        """POST to the review admin's approve URL as a platform reviewer, on the public schema and platform host."""
        connection.set_schema_to_public()
        try:
            reviewer = get_user_model().objects.create_user(
                username='acme-test-e2e-reviewer', email='acme-test-e2e-reviewer@example.test', password=None)
            reviewer.is_staff = True
            reviewer.save()
            reviewer.user_permissions.add(Permission.objects.get(codename='review_store_theme',
                                                                 content_type__app_label='themes'))
            reviewer = get_user_model().objects.get(pk=reviewer.pk)
            path = reverse('admin:themes_storethemereview_approve', args=[version.pk])
            request = RequestFactory().post(path, {}, HTTP_HOST=PLATFORM_HOST)
            request.user = reviewer
            request.session = {}
            request._messages = FallbackStorage(request)
            request._dont_enforce_csrf_checks = True
            match = resolve(path)
            with self.captureOnCommitCallbacks(execute=True):  # the approval warms the theme cache on commit
                response = match.func(request, *match.args, **match.kwargs)
            self.assertEqual(response.status_code, 302)
        finally:
            connection.set_tenant(self.tenant)

    # --- the flow -----------------------------------------------------------------------------------------------

    def test_upload_preview_submit_approve_live_rollback(self):
        version = self.upload()
        self.assertEqual(version.status, ThemeVersion.STATUS_INSTALLED)
        self.assertEqual(version.key_id, 'acme-test-key-store')
        self.assertTrue(self.clamd.received, 'the package went through the scanner')
        self.assertNotIn(MARKER, self.catalogue(self.shopper, served=self.previous))

        # Preview: the uploader sees the theme; a shopper does not.
        response = self.action(self.uploader_client, version, 'preview')
        self.assertEqual(response['Location'], '/')
        self.assertIn(MARKER, self.catalogue(self.uploader_client, served=version))
        self.assertNotIn(MARKER, self.catalogue(self.shopper, served=self.previous))
        self.assertNotIn(MARKER, self.catalogue(self.publisher_client, served=self.previous))

        self.action(self.uploader_client, version, 'submit')
        version.refresh_from_db()
        self.assertEqual(version.status, ThemeVersion.STATUS_SUBMITTED)

        self.platform_approve(version)
        version.refresh_from_db()
        self.assertEqual(version.status, ThemeVersion.STATUS_APPROVED)
        self.assertNotIn(MARKER, self.catalogue(self.shopper, served=self.previous))  # approved is not live

        self.action(self.publisher_client, version, 'make_live', lock_version='1')
        self.assertEqual(TenantThemePin.objects.get(tenant=self.tenant).version_id, version.pk)
        self.assertIn(MARKER, self.catalogue(self.shopper, served=version))
        self.assertIn(MARKER, self.catalogue(TenantClient(self.tenant), served=version))  # a new shopper

        self.action(self.publisher_client, version, 'rollback', lock_version='2')
        pin = TenantThemePin.objects.get(tenant=self.tenant)
        self.assertEqual((pin.version_id, pin.previous_version_id), (self.previous.pk, version.pk))
        self.assertNotIn(MARKER, self.catalogue(self.shopper, served=self.previous))
        self.assertIn(PREVIOUS_MARKER, self.catalogue(TenantClient(self.tenant), served=self.previous))

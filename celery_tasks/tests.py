import os
from unittest import mock

from django.test import SimpleTestCase

from celery_tasks.wordpress_import_tasks import import_categories_from_wordpress

CREDENTIALS = {'host': 'https://shop.example.test', 'consumer_key': 'ck_ACME-TEST',
               'consumer_secret': 'cs_ACME-TEST'}


class WordpressImportCredentialsTests(SimpleTestCase):
    def test_each_credential_is_required(self):
        for missing in CREDENTIALS:
            kwargs = {k: v for k, v in CREDENTIALS.items() if k != missing}
            with self.subTest(missing=missing), mock.patch('celery_tasks.wordpress_import_tasks.Client') as client:
                with self.assertRaisesMessage(ValueError, missing):
                    import_categories_from_wordpress(**kwargs)
                client.assert_not_called()

    def test_empty_credential_is_rejected(self):
        with mock.patch('celery_tasks.wordpress_import_tasks.Client') as client:
            with self.assertRaisesMessage(ValueError, 'consumer_secret'):
                import_categories_from_wordpress(**dict(CREDENTIALS, consumer_secret=''))
            client.assert_not_called()

    def test_passes_given_credentials_to_client(self):
        # SimpleTestCase has no tenant/database, so the plan gate is mocked here; the real gate is covered in
        # apps.subscriptions.tests.test_importers.
        with mock.patch('celery_tasks.wordpress_import_tasks.Client') as client, \
                mock.patch('celery_tasks.wordpress_import_tasks.require_feature'), \
                mock.patch('celery_tasks.wordpress_import_tasks.get_categories', return_value=[]), \
                mock.patch('celery_tasks.wordpress_import_tasks.get_products', return_value=[]):
            import_categories_from_wordpress(**CREDENTIALS)
        client.assert_called_once_with(url='https://shop.example.test', consumer_key='ck_ACME-TEST',
                                       consumer_secret='cs_ACME-TEST')


class WorkerSettingsImportTests(SimpleTestCase):
    """`celery -A e_store_primzel.settings worker` imports the settings package before Django has set itself up.
    A settings module that reads django.conf.settings at import time then freezes a half-built settings object
    (no INSTALLED_APPS), and the worker registers no tasks at all."""

    def test_worker_style_import_sees_complete_settings(self):
        import subprocess
        import sys

        from django.conf import settings

        script = (
            'from e_store_primzel.settings import celery_app\n'
            'from django.conf import settings\n'
            'celery_app.loader.import_default_modules()\n'
            "print('apps', len(settings.INSTALLED_APPS))\n"
            "print('middleware', len(settings.MIDDLEWARE))\n"
        )
        env = dict(os.environ, DJANGO_SETTINGS_MODULE='e_store_primzel.settings')
        result = subprocess.run([sys.executable, '-c', script], cwd=str(settings.BASE_DIR), env=env,
                                capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])
        lines = dict(line.split(' ', 1) for line in result.stdout.splitlines()
                     if line.startswith(('apps ', 'middleware ')))
        self.assertEqual(lines.get('apps'), str(len(settings.INSTALLED_APPS)))
        self.assertEqual(lines.get('middleware'), str(len(settings.MIDDLEWARE)))

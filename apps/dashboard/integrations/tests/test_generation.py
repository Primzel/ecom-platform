"""Cross-worker cache invalidation: each gunicorn worker has its own LocMemCache, so a write handled by one worker
must make every other worker's cached storefront config stale. Two LocMemCache instances stand in for two workers."""
from unittest import mock

from django.core.cache.backends.locmem import LocMemCache
from django.db import IntegrityError, connection, transaction
from django.test.utils import CaptureQueriesContext

from apps.dashboard.integrations import services, zones
from apps.dashboard.integrations.models import IntegrationsState
from apps.dashboard.integrations.tests.utils import TenantTestCase, manager, script_data, scripter

GA4 = {'enabled': True, 'config': {'measurement_id': 'G-TEST0001'}}


def worker(name):
    return LocMemCache('acme-test-worker-' + name, {})


class GenerationTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        self.worker_a, self.worker_b = worker('a'), worker('b')
        self.addCleanup(self.worker_a.clear)
        self.addCleanup(self.worker_b.clear)
        self.manager = manager()
        services.save_integration('ga4', GA4, None, self.manager)

    def on(self, cache):
        return mock.patch.object(services, 'cache', cache)

    def providers(self):
        return [provider.key for provider, _ in services.active_tags(self.tenant, zones.GENERAL).integrations]

    def test_write_on_one_worker_is_seen_by_another(self):
        with self.on(self.worker_a):
            self.assertEqual(self.providers(), ['ga4'])
            self.assertIsNotNone(self.worker_a.get(services.cache_key()))
        with self.on(self.worker_b):
            services.save_integration('ga4', dict(GA4, enabled=False), 1, self.manager)
        # Worker B never touched worker A's cache, and no on-commit callback ran (TestCase), yet A reads fresh.
        self.assertIsNotNone(self.worker_a.get(services.cache_key()))
        with self.on(self.worker_a):
            self.assertEqual(self.providers(), [])

    def test_script_and_consent_writes_also_invalidate_other_workers(self):
        with self.on(self.worker_a):
            self.assertEqual(services.active_tags(self.tenant, zones.GENERAL).scripts, ())
        with self.on(self.worker_b):
            script = services.create_script(script_data(), scripter(), True)
        with self.on(self.worker_a):
            self.assertEqual([s['id'] for s in services.active_tags(self.tenant, zones.GENERAL).scripts],
                             [script.pk])
        with self.on(self.worker_b):
            services.delete_script(script.pk, 1, scripter('acme-test-scripter-2'))
        with self.on(self.worker_a):
            self.assertEqual(services.active_tags(self.tenant, zones.GENERAL).scripts, ())
        with self.on(self.worker_b):
            services.save_consent({'banner_enabled': False, 'banner_text': 'ACME-TEST', 'privacy_url': '',
                                   'reprompt': False}, None, self.manager)
        with self.on(self.worker_a):
            self.assertFalse(services.active_tags(self.tenant, zones.GENERAL).consent['banner_enabled'])

    def test_cache_hit_costs_one_primary_key_query(self):
        with self.on(self.worker_a):
            services.stored_config()
            with CaptureQueriesContext(connection) as captured:
                services.stored_config()
        # django-tenants sets the search path per cursor; that is not a data query.
        queries = [q['sql'] for q in captured.captured_queries if not q['sql'].startswith('SET search_path')]
        self.assertEqual(len(queries), 1, queries)
        self.assertIn('integrations_integrationsstate', queries[0])

    def test_every_write_bumps_the_generation(self):
        start = IntegrationsState.objects.get(pk=1).generation
        services.save_integration('ga4', dict(GA4, enabled=False), 1, self.manager)
        self.assertEqual(IntegrationsState.objects.get(pk=1).generation, start + 1)

    def test_failed_write_does_not_bump_the_generation(self):
        start = IntegrationsState.objects.get(pk=1).generation
        with self.assertRaises(services.StaleError):
            services.save_integration('ga4', GA4, 7, self.manager)
        self.assertEqual(IntegrationsState.objects.get(pk=1).generation, start)

    def test_state_is_a_singleton(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            IntegrationsState.objects.create(pk=2, generation=1)

from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase

from apps.subscriptions import registry


class RegistryTests(SimpleTestCase):
    def test_catalogue_keys_are_registered(self):
        keys = [d.key for d in registry.all_definitions()]
        for key in ('dashboard.banners', 'catalogue.max_products', 'payments.gateway.cod',
                    'branding.remove_powered_by', 'domains.max_custom'):
            self.assertIn(key, keys)
        self.assertEqual(len(keys), len(set(keys)))

    def test_defaults_deny_except_cod(self):
        for d in registry.all_definitions():
            if d.key == 'payments.gateway.cod':
                self.assertIs(d.default, True)
            elif d.kind == registry.FEATURE:
                self.assertIs(d.default, False, d.key)
            else:
                self.assertEqual(d.default, 0, d.key)

    def test_get(self):
        self.assertEqual(registry.get('catalogue.max_products').kind, registry.LIMIT)
        self.assertIsNone(registry.get('acme-test.unknown'))

    def test_register_rejects_duplicates_and_bad_values(self):
        with self.assertRaises(ImproperlyConfigured):
            registry.register('dashboard.banners', registry.FEATURE, 'x', 'x', False)
        with self.assertRaises(ImproperlyConfigured):
            registry.register('acme-test.bad-kind', 'other', 'x', 'x', False)
        with self.assertRaises(ImproperlyConfigured):
            registry.register('acme-test.bad-feature', registry.FEATURE, 'x', 'x', 1)
        with self.assertRaises(ImproperlyConfigured):
            registry.register('acme-test.bad-limit', registry.LIMIT, 'x', 'x', -1)
        self.assertIsNone(registry.get('acme-test.bad-limit'))

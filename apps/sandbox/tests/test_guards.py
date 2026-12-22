"""Safety guards for the sandbox seeder. All values are obviously fake."""
from django.test import SimpleTestCase, override_settings

from apps.sandbox import guards
from apps.sandbox.guards import SeedRefused

ALLOWED = dict(DEBUG=False, SANDBOX_SEED_ALLOWED=True, SANDBOX_SEED_SCHEMAS=[],
               SANDBOX_SEED_DB_HOSTS=['localhost', 'psql.primzel.com'])


@override_settings(**ALLOWED)
class EnvironmentGuardTests(SimpleTestCase):
    def test_allowed_by_explicit_flag(self):
        guards.check_environment()

    @override_settings(SANDBOX_SEED_ALLOWED=False, DEBUG=True)
    def test_allowed_by_debug(self):
        guards.check_environment()

    @override_settings(SANDBOX_SEED_ALLOWED=False, DEBUG=False)
    def test_refused_without_flag_or_debug(self):
        with self.assertRaisesMessage(SeedRefused, 'SANDBOX_SEED_ALLOWED'):
            guards.check_environment()


@override_settings(**ALLOWED)
class SchemaGuardTests(SimpleTestCase):
    def test_tenant_schema_allowed(self):
        guards.check_schema('acme_test')

    def test_public_schema_refused_for_tenant_seeders(self):
        with self.assertRaisesMessage(SeedRefused, 'public schema'):
            guards.check_schema('public')

    def test_public_schema_allowed_when_asked(self):
        guards.check_schema('public', public_allowed=True)

    @override_settings(SANDBOX_SEED_SCHEMAS=['acme_test'])
    def test_unlisted_schema_refused_when_list_is_set(self):
        guards.check_schema('acme_test')
        with self.assertRaisesMessage(SeedRefused, 'SANDBOX_SEED_SCHEMAS'):
            guards.check_schema('acme_other')

    @override_settings(SANDBOX_SEED_SCHEMAS=['acme_test'])
    def test_public_schema_needs_no_listing(self):
        guards.check_schema('public', public_allowed=True)


@override_settings(**ALLOWED)
class DatabaseHostGuardTests(SimpleTestCase):
    def test_listed_host_allowed(self):
        guards.check_database_host('psql.primzel.com')

    def test_host_match_ignores_case(self):
        guards.check_database_host('LocalHost')

    def test_unlisted_host_refused(self):
        with self.assertRaisesMessage(SeedRefused, 'SANDBOX_SEED_DB_HOSTS'):
            guards.check_database_host('acme-test.db.example.test')

    def test_override_allows_unlisted_host_with_explicit_flag(self):
        guards.check_database_host('acme-test.db.example.test', override=True)

    @override_settings(SANDBOX_SEED_ALLOWED=False, DEBUG=True)
    def test_override_ignored_when_only_debug_is_on(self):
        with self.assertRaises(SeedRefused):
            guards.check_database_host('acme-test.db.example.test', override=True)

    def test_defaults_to_the_connection_host(self):
        with override_settings(SANDBOX_SEED_DB_HOSTS=['acme-test.invalid']):
            with self.assertRaises(SeedRefused):
                guards.check_database_host()


class LiveKeyGuardTests(SimpleTestCase):
    def test_live_stripe_keys_detected(self):
        for value in ('sk_live_FAKE123', 'pk_live_FAKE123', 'rk_live_FAKE123', '  SK_LIVE_FAKE123'):
            with self.subTest(value=value):
                self.assertTrue(guards.is_live_key(value))

    def test_test_and_placeholder_keys_pass(self):
        for value in ('sk_test_FAKE123', 'pk_test_FAKE123', 'ACME-TEST-pub', '', None):
            with self.subTest(value=value):
                self.assertFalse(guards.is_live_key(value))
                guards.check_not_live('ACME-TEST key', value)

    def test_refusal_names_the_setting_but_never_the_value(self):
        with self.assertRaises(SeedRefused) as raised:
            guards.check_not_live('SEED_STRIPE_TEST_SECRET_KEY', 'sk_live_FAKE_SECRET_VALUE')
        message = str(raised.exception)
        self.assertIn('SEED_STRIPE_TEST_SECRET_KEY', message)
        self.assertNotIn('FAKE_SECRET_VALUE', message)
        self.assertNotIn('sk_live_', message)


@override_settings(**ALLOWED)
class CheckAllTests(SimpleTestCase):
    def test_runs_every_check(self):
        guards.check_all('acme_test', db_host='localhost')

    @override_settings(SANDBOX_SEED_ALLOWED=False, DEBUG=False)
    def test_environment_checked_first(self):
        with self.assertRaisesMessage(SeedRefused, 'SANDBOX_SEED_ALLOWED'):
            guards.check_all('public', db_host='acme-test.invalid')

    def test_schema_checked(self):
        with self.assertRaises(SeedRefused):
            guards.check_all('public', db_host='localhost')

    def test_database_host_checked(self):
        with self.assertRaises(SeedRefused):
            guards.check_all('acme_test', db_host='acme-test.invalid')

    def test_refusal_is_a_command_error(self):
        from django.core.management import CommandError
        self.assertTrue(issubclass(SeedRefused, CommandError))

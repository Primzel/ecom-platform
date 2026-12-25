"""ThemeAwareTestRunner installs platform themes only into a test database this run created, never into the
developer's real database. Unit-level: Django's own setup_databases is stubbed, nothing touches a database."""
from types import SimpleNamespace
from unittest import mock

from django.test import SimpleTestCase
from django.test.runner import DiscoverRunner

from apps.themes import testing


def fake_connection(name, alias='default', test_name=None):
    return SimpleNamespace(alias=alias, settings_dict={'NAME': name, 'TEST': {'NAME': test_name}})


class SetupDatabasesGuardTests(SimpleTestCase):
    def setup_databases(self, old_config):
        runner = testing.ThemeAwareTestRunner(verbosity=0)
        with mock.patch.object(DiscoverRunner, 'setup_databases', return_value=old_config), \
                mock.patch.object(testing, 'install_platform_themes') as install:
            self.assertIs(runner.setup_databases(), old_config)
        return install

    def test_no_test_database_created_installs_nothing(self):
        self.setup_databases([]).assert_not_called()

    def test_a_database_without_the_test_prefix_is_never_written(self):
        install = self.setup_databases([(fake_connection('acme_test_dev'), 'acme_test_dev', True)])
        install.assert_not_called()

    def test_only_another_alias_created_installs_nothing(self):
        install = self.setup_databases([(fake_connection('test_acme_other', alias='other'), 'acme_other', True)])
        install.assert_not_called()

    def test_a_created_test_database_gets_the_platform_themes(self):
        self.setup_databases([(fake_connection('test_acme_dev'), 'acme_dev', True)]).assert_called_once_with()
        # keepdb reuses the test database (destroy=False): still this run's test database.
        self.setup_databases([(fake_connection('test_acme_dev'), 'acme_dev', False)]).assert_called_once_with()

    def test_an_explicitly_configured_test_name_counts(self):
        install = self.setup_databases([(fake_connection('acme_ci_db', test_name='acme_ci_db'), 'acme_dev', True)])
        install.assert_called_once_with()

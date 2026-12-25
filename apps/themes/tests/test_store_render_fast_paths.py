"""Final review round 2: the render-path shortcuts added for the 3% budget must give the same answers as the full
checks (SI-10, AC-4). All data is obviously fake (ACME-TEST)."""
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from django.contrib.auth import get_user_model
from django.http import HttpRequest
from django.template.loader import render_to_string
from django.test import SimpleTestCase, override_settings

from apps.dashboard.configurable_menu.tests.utils import TenantTestCase
from apps.themes import safe_template, store_validate
from apps.themes.tests.helpers import unsaved_version

SECRET = 'ACME-TEST-NESTED-SECRET'


class Lying:
    """Reports another class than its own (as a LazyObject or a mock can): never decided by class."""

    @property
    def __class__(self):
        return int


class NestedGuardTests(TenantTestCase):
    """Nested store renders on the same Context only re-check names pushed above the enclosing guard or written into
    it. A name a tag writes into the enclosing guard is still hidden from the nested template, as the full check
    would do."""

    def setUp(self):
        super().setUp()
        safe_template._logged.clear()
        self.folder = Path(tempfile.mkdtemp(prefix='acme-test-nested-'))
        (self.folder / 'templates/theme').mkdir(parents=True)
        cache = SimpleNamespace(ensure=lambda version: self.folder)
        for patcher in (mock.patch('apps.themes.loader.get_cache', return_value=cache),
                        mock.patch('apps.themes.loader.active_theme', return_value=unsaved_version(tier='store'))):
            patcher.start()
            self.addCleanup(patcher.stop)

    def write(self, name, text):
        (self.folder / 'templates/theme' / name).write_text(text)

    def render(self, context):
        return render_to_string('theme/outer.html', context)

    def test_a_refused_name_a_tag_writes_is_hidden_from_the_nested_template(self):
        # `acme_test_unlisted` is not a context root: the full check hides it in every store render.
        self.write('outer.html', '{% firstof "' + SECRET + '" as acme_test_unlisted %}'
                                 '[{% include "theme/inner.html" %}]')
        self.write('inner.html', '{{ acme_test_unlisted }}')
        self.assertEqual(self.render({}), '[]')

    def test_a_refused_name_pushed_above_the_guard_is_hidden(self):
        self.write('outer.html', '{% with acme_test_unlisted="' + SECRET + '" %}'
                                 '[{% include "theme/inner.html" %}]{% endwith %}')
        self.write('inner.html', '{{ acme_test_unlisted }}')
        self.assertEqual(self.render({}), '[]')

    def test_allowed_names_still_reach_the_nested_template(self):
        self.write('outer.html', '{% with product="ACME-TEST-PRODUCT" %}[{% include "theme/inner.html" %}]'
                                 '{% endwith %}')
        self.write('inner.html', '{{ product }}')
        self.assertEqual(self.render({}), '[ACME-TEST-PRODUCT]')

    def test_shared_data_pushed_above_the_guard_is_hidden(self):
        self.write('outer.html', '{% with product=tenant_row %}[{% include "theme/inner.html" %}]{% endwith %}')
        self.write('inner.html', '{{ product }}')
        self.assertEqual(self.render({'tenant_row': self.tenant}), '[]')


class ClassShortcutTests(SimpleTestCase):
    def test_tag_argument_class_answers(self):
        self.assertIs(safe_template._tag_argument_class(type(None)), True)
        self.assertIs(safe_template._tag_argument_class(HttpRequest), True)
        self.assertIs(safe_template._tag_argument_class(int), True)
        self.assertIs(safe_template._tag_argument_class(object), False)
        self.assertIsNone(safe_template._tag_argument_class(Lying))  # decided per object
        self.assertIsNone(safe_template._tag_argument_class(get_user_model()))
        self.assertIsNone(safe_template._tag_argument_class(list))

    def test_prints_by_class_never_covers_users_containers_or_lying_classes(self):
        self.assertTrue(safe_template._prints_by_class(str))
        self.assertTrue(safe_template._prints_by_class(int))
        for cls in (get_user_model(), list, dict, Lying, object):
            with self.subTest(cls=cls):
                self.assertFalse(safe_template._prints_by_class(cls))


class LoaderVerdictMemoTests(SimpleTestCase):
    def test_answers_match_the_full_checks_and_follow_setting_changes(self):
        for name in ('oscar/catalogue/browse.html', 'dashboard/index.html', 'oscar/checkout/preview.html',
                     'theme/acme-test.html', '../acme-test.html'):
            with self.subTest(name=name):
                full = store_validate.is_platform_template(name) or not store_validate.is_store_template_allowed(name)
                self.assertEqual(store_validate.store_tier_refuses(name), full)
        self.assertFalse(store_validate.store_tier_refuses('theme/acme-test.html'))
        with override_settings(THEME_STORE_TEMPLATE_ALLOW=('oscar/**',)):
            self.assertTrue(store_validate.store_tier_refuses('theme/acme-test.html'))
        self.assertFalse(store_validate.store_tier_refuses('theme/acme-test.html'))

"""Category slugs are transliterated from the name, so non-Latin names can grow past the column (max 255)."""
from oscar.core.loading import get_model

from apps.catalogue.tests.utils import TenantTestCase

Category = get_model('catalogue', 'Category')

LONG_UNICODE = ('ACME-TEST ' + '日' * 100 + ' العربية ' * 10)[:255]


class CategorySlugTests(TenantTestCase):
    def setUp(self):
        self.max_length = Category._meta.get_field('slug').max_length

    def test_category_model_is_the_fork(self):
        self.assertEqual(Category.__module__, 'apps.catalogue.models')

    def test_long_unicode_name_saves_with_a_slug_that_fits(self):
        root = Category.add_root(name=LONG_UNICODE)
        child = root.add_child(name=LONG_UNICODE)
        for category in (root, child):
            category.refresh_from_db()
            self.assertTrue(category.slug)
            self.assertLessEqual(len(category.slug), self.max_length)
            self.assertFalse(category.slug.endswith('-'))
        self.assertTrue(child.get_absolute_url())

    def test_short_name_slug_is_unchanged(self):
        self.assertEqual(Category.add_root(name='ACME-TEST Short name').slug, 'acme-test-short-name')

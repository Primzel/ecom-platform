import importlib

from django.apps import apps as django_apps
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.test import SimpleTestCase

from apps.dashboard.configurable_menu.models import validate_menu_url
from apps.dashboard.configurable_menu.tests.utils import (TenantTestCase, Menu, MenuItem, make_category, make_item, make_menu,
                                                          make_page, make_product)


class ValidateMenuUrlTests(SimpleTestCase):
    def test_accepts_http_https_and_site_paths(self):
        for value in ('https://example.test/a?b=1', 'http://example.test', '/sale/', '/'):
            with self.subTest(value=value):
                validate_menu_url(value)

    def test_rejects_unsafe_or_malformed_values(self):
        for value in ('javascript:alert(1)', 'JavaScript:alert(1)', 'data:text/html,x', '//evil.example.test',
                      '/\\evil.example.test', 'ftp://example.test', 'https://', 'sale', '', ' /x', '/x ',
                      '/a\nb'):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                validate_menu_url(value)


class MenuItemLinkTests(TenantTestCase):
    def setUp(self):
        self.menu = make_menu()

    def test_clean_requires_the_target_of_the_link_type(self):
        for link_type, field in MenuItem.TARGET_FIELDS.items():
            item = MenuItem(name='ACME-TEST', patner_menu=self.menu, link_type=link_type)
            with self.subTest(link_type=link_type), self.assertRaises(ValidationError) as ctx:
                item.clean()
            self.assertIn(field, ctx.exception.message_dict)

    def test_clean_rejects_unknown_link_type(self):
        item = MenuItem(name='ACME-TEST', patner_menu=self.menu, link_type='nope')
        with self.assertRaises(ValidationError) as ctx:
            item.clean()
        self.assertIn('link_type', ctx.exception.message_dict)

    def test_save_clears_targets_of_other_link_types(self):
        category = make_category()
        item = make_item(self.menu, link_type='url', link_url='/acme-test/')
        item.link_type = MenuItem.LINK_CATEGORY
        item.link_category = category
        item.save()
        item.refresh_from_db()
        self.assertEqual(item.link_url, '')
        self.assertEqual(item.link_category, category)

    def test_get_link_url_for_each_link_type(self):
        category, product, page = make_category(), make_product(), make_page()
        cases = [
            (dict(link_type='category', link_category=category), category.get_absolute_url()),
            (dict(link_type='product', link_product=product), product.get_absolute_url()),
            (dict(link_type='page', link_page=page), page.get_absolute_url()),
            (dict(link_type='url', link_url='https://example.test/x'), 'https://example.test/x'),
        ]
        for fields, expected in cases:
            with self.subTest(link_type=fields['link_type']):
                self.assertEqual(make_item(self.menu, **fields).get_link_url(), expected)

    def test_get_link_url_is_none_for_missing_hidden_or_unsafe_targets(self):
        hidden_category = make_category(name='ACME-TEST Hidden', is_public=False)
        hidden_product = make_product(is_public=False)
        deleted_page = make_page()
        on_hidden_category = make_item(self.menu, link_type='category', link_category=hidden_category)
        on_hidden_product = make_item(self.menu, link_type='product', link_product=hidden_product)
        on_deleted_page = make_item(self.menu, link_type='page', link_page=deleted_page)
        unsafe = make_item(self.menu)
        MenuItem.objects.filter(pk=unsafe.pk).update(link_url='javascript:alert(1)')
        deleted_page.delete()

        for item in (on_hidden_category, on_hidden_product, on_deleted_page, unsafe):
            item.refresh_from_db()
            with self.subTest(item=item.link_type):
                self.assertIsNone(item.get_link_url())

    def test_get_target_label(self):
        parent = make_category(name='ACME-TEST Clothes')
        child = make_category(name='ACME-TEST Shirts', parent=parent)
        self.assertEqual(make_item(self.menu, link_type='category', link_category=child).get_target_label(),
                         'ACME-TEST Clothes > ACME-TEST Shirts')
        self.assertEqual(make_item(self.menu, link_url='/acme-test/').get_target_label(), '/acme-test/')

    def test_items_are_ordered_by_tree_path(self):
        self.assertEqual(MenuItem._meta.ordering, ['path'])


class PrimaryMenuTests(TenantTestCase):
    def test_make_primary_unsets_other_menus(self):
        first = make_menu(title='ACME-TEST One', primary=True)
        second = make_menu(title='ACME-TEST Two')
        second.make_primary()
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertFalse(first.is_primary)
        self.assertTrue(second.is_primary)

    def test_database_allows_only_one_primary_menu(self):
        make_menu(title='ACME-TEST One', primary=True)
        with self.assertRaises(IntegrityError), transaction.atomic():
            make_menu(title='ACME-TEST Two', primary=True)

    def test_touch_changes_the_version(self):
        menu = make_menu()
        before = menu.version
        menu.touch()
        menu.refresh_from_db()
        self.assertNotEqual(menu.version, before)


class DataMigrationTests(TenantTestCase):
    def test_items_link_to_their_first_included_category_or_become_hidden(self):
        migration = importlib.import_module(
            'apps.dashboard.configurable_menu.migrations.0010_menu_item_links_data')
        menu = make_menu()
        category = make_category()
        with_category = make_item(menu, name='ACME-TEST With')
        with_category.included_categories.add(category)
        without = make_item(menu, name='ACME-TEST Without')

        migration.forwards(django_apps, None)

        with_category.refresh_from_db()
        without.refresh_from_db()
        self.assertEqual((with_category.link_type, with_category.link_category), ('category', category))
        self.assertEqual((without.link_type, without.link_url, without.is_public), ('url', '/', False))


class MenuItemSlugTests(TenantTestCase):
    """Slugs are transliterated from the label, so non-Latin labels can grow past the column (max 255)."""
    LONG_UNICODE = 'ACME-TEST ' + '日' * 100 + ' العربية ' * 10

    def setUp(self):
        self.menu = make_menu()
        self.max_length = MenuItem._meta.get_field('slug').max_length

    def test_long_unicode_label_saves_with_a_slug_that_fits(self):
        item = make_item(self.menu, name=self.LONG_UNICODE[:255])
        item.refresh_from_db()
        self.assertTrue(item.slug)
        self.assertLessEqual(len(item.slug), self.max_length)
        self.assertFalse(item.slug.endswith('-'))

    def test_short_label_slug_is_unchanged(self):
        self.assertEqual(make_item(self.menu, name='ACME-TEST Short label').slug, 'acme-test-short-label')


class FooterMenuModelTests(TenantTestCase):
    def test_make_footer_moves_the_flag(self):
        first = make_menu(title='ACME-TEST Footer A')
        second = make_menu(title='ACME-TEST Footer B')
        first.make_footer()
        second.make_footer()
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual((first.is_footer, second.is_footer), (False, True))

    def test_database_allows_one_footer_menu(self):
        make_menu(title='ACME-TEST Footer A').make_footer()
        with self.assertRaises(IntegrityError), transaction.atomic():
            Menu.objects.create(title='ACME-TEST Footer B', is_footer=True)

    def test_database_refuses_a_menu_that_is_primary_and_footer(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            Menu.objects.create(title='ACME-TEST Both', is_primary=True, is_footer=True)

    def test_str_marks_the_footer_menu(self):
        menu = make_menu(title='ACME-TEST Footer')
        menu.make_footer()
        self.assertEqual(str(menu), 'ACME-TEST Footer (footer)')

    def test_old_code_that_leaves_out_is_footer_can_still_insert_a_menu(self):
        # During a deploy (or after a code rollback) code without the field inserts menus; the database
        # default keeps that insert from failing on the NOT NULL column.
        menu = Menu(title='ACME-TEST Old code')
        fields = [f for f in Menu._meta.concrete_fields if not f.primary_key and f.name != 'is_footer']
        for field in fields:
            field.pre_save(menu, add=True)
        columns = ', '.join(connection.ops.quote_name(f.column) for f in fields)
        placeholders = ', '.join(['%s'] * len(fields))
        values = [f.get_db_prep_save(f.value_from_object(menu), connection) for f in fields]
        with connection.cursor() as cursor:
            cursor.execute('INSERT INTO {} ({}) VALUES ({})'.format(
                connection.ops.quote_name(Menu._meta.db_table), columns, placeholders), values)
        self.assertFalse(Menu.objects.get(title='ACME-TEST Old code').is_footer)

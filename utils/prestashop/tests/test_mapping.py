from decimal import Decimal

from django.test import SimpleTestCase

from utils.prestashop.mapping import build_category_paths, lang_value, to_product_record

ROOT = {'id': 1, 'id_parent': '0', 'is_root_category': '0', 'name': [{'id': '1', 'value': 'Root'}]}
HOME = {'id': 2, 'id_parent': '1', 'is_root_category': '1', 'name': [{'id': '1', 'value': 'Home'}]}
CLOTHES = {'id': 3, 'id_parent': '2', 'is_root_category': '0',
           'name': [{'id': '1', 'value': 'Clothes'}, {'id': '2', 'value': 'Vetements'}]}
MEN = {'id': 4, 'id_parent': '3', 'is_root_category': '0', 'name': [{'id': '1', 'value': 'Men > Boys'}]}


def ps_product(**overrides):
    product = {
        'id': 7,
        'reference': 'ACME-TEST-001',
        'name': [{'id': '1', 'value': 'Test Shirt'}],
        'description': [{'id': '1', 'value': '<p>Long</p>'}],
        'description_short': [{'id': '1', 'value': '<p>Short</p>'}],
        'link_rewrite': [{'id': '1', 'value': 'test-shirt'}],
        'price': '19.990000',
        'active': '1',
        'is_virtual': '0',
        'id_category_default': '4',
        'associations': {
            'categories': [{'id': '3'}, {'id': '4'}, {'id': '2'}],
            'images': [{'id': '11'}, {'id': '12'}],
        },
    }
    product.update(overrides)
    return product


class LangValueTests(SimpleTestCase):
    def test_picks_requested_language(self):
        self.assertEqual(lang_value(CLOTHES['name'], 2), 'Vetements')

    def test_falls_back_to_first_language(self):
        self.assertEqual(lang_value(CLOTHES['name'], 9), 'Clothes')

    def test_plain_string_and_empty(self):
        self.assertEqual(lang_value('Plain', 1), 'Plain')
        self.assertEqual(lang_value(None, 1), '')
        self.assertEqual(lang_value([], 1), '')


class CategoryPathTests(SimpleTestCase):
    def test_skips_root_and_home_and_builds_paths(self):
        paths = build_category_paths([ROOT, HOME, CLOTHES, MEN], language_id=1)
        self.assertEqual(paths, {3: 'Clothes', 4: 'Clothes > Men - Boys'})

    def test_orphan_parent_is_treated_as_top_level(self):
        orphan = {'id': 9, 'id_parent': '99', 'is_root_category': '0', 'name': 'Orphan'}
        self.assertEqual(build_category_paths([orphan], language_id=1), {9: 'Orphan'})


class ProductRecordTests(SimpleTestCase):
    paths = {3: 'Clothes', 4: 'Clothes > Men'}

    def test_maps_core_fields(self):
        record = to_product_record(ps_product(), self.paths, stock={7: 5}, language_id=1)
        self.assertEqual(record['upc'], 'ACME-TEST-001')
        self.assertEqual(record['title'], 'Test Shirt')
        self.assertEqual(record['description'], '<p>Long</p>')
        self.assertEqual(record['slug'], 'test-shirt')
        self.assertEqual(record['price'], Decimal('19.99'))
        self.assertEqual(record['num_in_stock'], 5)
        self.assertTrue(record['is_public'])
        self.assertTrue(record['requires_shipping'])
        self.assertEqual(record['image_ids'], ['11', '12'])

    def test_category_paths_skip_unknown_and_dedupe(self):
        record = to_product_record(ps_product(), self.paths, stock={}, language_id=1)
        self.assertEqual(record['categories'], ['Clothes', 'Clothes > Men'])

    def test_missing_reference_uses_stable_fallback(self):
        record = to_product_record(ps_product(reference=''), self.paths, stock={}, language_id=1)
        self.assertEqual(record['upc'], 'PS-7')

    def test_short_description_used_when_long_is_empty(self):
        record = to_product_record(ps_product(description=[{'id': '1', 'value': ''}]), self.paths, stock={},
                                   language_id=1)
        self.assertEqual(record['description'], '<p>Short</p>')

    def test_inactive_virtual_product_without_stock(self):
        record = to_product_record(ps_product(active='0', is_virtual='1', associations={}), self.paths, stock={},
                                   language_id=1)
        self.assertFalse(record['is_public'])
        self.assertFalse(record['requires_shipping'])
        self.assertEqual(record['num_in_stock'], 0)
        self.assertEqual(record['image_ids'], [])
        self.assertEqual(record['categories'], [])

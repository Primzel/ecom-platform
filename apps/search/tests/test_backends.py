from apps.catalogue.tests.utils import TSHIRT, TenantTestCase, make_parent, make_standalone
from apps.search.facets import base_sqs


class BrowsableSimpleBackendTests(TenantTestCase):
    """Listings only show browsable products: public parents and standalones, never child variants."""

    def setUp(self):
        make_parent('ACME-TEST-TSHIRT', TSHIRT)
        make_standalone('ACME-TEST-STANDALONE')
        make_standalone('ACME-TEST-HIDDEN', is_public=False)

    @staticmethod
    def titles(sqs):
        return sorted(result.object.title for result in sqs)

    def test_browse_lists_parents_and_standalones_only(self):
        self.assertEqual(self.titles(base_sqs()), ['ACME-TEST-STANDALONE', 'ACME-TEST-TSHIRT'])

    def test_keyword_search_excludes_children_and_non_public(self):
        self.assertEqual(self.titles(base_sqs().auto_query('ACME-TEST-TSHIRT')), ['ACME-TEST-TSHIRT'])
        self.assertEqual(self.titles(base_sqs().auto_query('ACME-TEST-HIDDEN')), [])

    def test_hit_count_matches_results(self):
        sqs = base_sqs()
        self.assertEqual(sqs.count(), 2)


class VariantValueSearchTests(TenantTestCase):
    """Words that describe a variant (colour, size, child title) find its parent, never the child itself."""

    def setUp(self):
        make_parent('ACME-TEST-TSHIRT', TSHIRT)  # red S, blue M, green L
        hoodie = make_parent('ACME-TEST-HOODIE', [('purple', 'XS', '30.00', 5), ('orange', 'M', '30.00', 5)])
        # A non-public variant must not make its parent findable by its values.
        hoodie.children.filter(attribute_values__value_text='purple').update(is_public=False)
        make_standalone('ACME-TEST-STANDALONE')

    @staticmethod
    def search(query):
        sqs = base_sqs().auto_query(query)
        return sorted(result.object.title for result in sqs), sqs.count()

    def test_attribute_value_finds_parent(self):
        self.assertEqual(self.search('green'), (['ACME-TEST-TSHIRT'], 1))

    def test_parent_title_and_variant_values_combine(self):
        self.assertEqual(self.search('TSHIRT red S'), (['ACME-TEST-TSHIRT'], 1))
        self.assertEqual(self.search('ACME-TEST orange'), (['ACME-TEST-HOODIE'], 1))

    def test_every_word_must_match_the_product_or_one_of_its_variants(self):
        self.assertEqual(self.search('TSHIRT orange'), ([], 0))

    def test_child_title_finds_parent(self):
        self.assertEqual(self.search('ACME-TEST-TSHIRT blue M'), (['ACME-TEST-TSHIRT'], 1))

    def test_non_public_variant_values_are_not_searchable(self):
        self.assertEqual(self.search('purple'), ([], 0))
        self.assertEqual(self.search('XS'), ([], 0))

    def test_parent_listed_once_when_several_variants_match(self):
        # "ACME-TEST-TSHIRT" is in the parent's title and in all three child titles.
        self.assertEqual(self.search('ACME-TEST-TSHIRT'), (['ACME-TEST-TSHIRT'], 1))

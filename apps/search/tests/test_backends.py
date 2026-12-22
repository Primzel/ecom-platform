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

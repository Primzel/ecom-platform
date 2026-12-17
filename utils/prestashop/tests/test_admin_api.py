from decimal import Decimal
from unittest import mock

from django.test import SimpleTestCase

from utils.prestashop.admin_api import AdminApiClient
from utils.prestashop.client import PrestaShopError
from utils.prestashop.mapping import lang_value
from utils.prestashop.sources import AdminApiSource

HOST = 'https://shop.example.test'


def response(json_data=None, status=200, content=b'', content_type='application/json'):
    resp = mock.Mock(status_code=status, content=content, headers={'Content-Type': content_type})
    resp.json.return_value = json_data
    resp.ok = status < 400
    return resp


def token(value='TOKEN-1', expires_in=3600):
    return response({'access_token': value, 'token_type': 'Bearer', 'expires_in': expires_in})


class AdminApiClientTests(SimpleTestCase):
    def make_client(self, gets=(), posts=(), page_size=2):
        session = mock.Mock()
        session.get.side_effect = list(gets)
        session.post.side_effect = list(posts)
        client = AdminApiClient(HOST + '/', 'ACME-TEST-ID', 'ACME-TEST-SECRET', session=session, page_size=page_size)
        return client, session

    def test_requests_token_with_client_credentials_and_scopes(self):
        client, session = self.make_client(gets=[response({'categoryId': 1})], posts=[token()])

        client.get('categories/1')

        url = session.post.call_args.args[0]
        data = session.post.call_args.kwargs['data']
        self.assertEqual(url, HOST + '/admin-api/access_token')
        self.assertIn(('grant_type', 'client_credentials'), data)
        self.assertIn(('client_id', 'ACME-TEST-ID'), data)
        self.assertIn(('client_secret', 'ACME-TEST-SECRET'), data)
        self.assertIn(('scope[]', 'product_read'), data)
        self.assertIn(('scope[]', 'category_read'), data)
        self.assertEqual(session.get.call_args.args[0], HOST + '/admin-api/categories/1')
        self.assertEqual(session.get.call_args.kwargs['headers']['Authorization'], 'Bearer TOKEN-1')

    def test_token_is_reused_and_refreshed_once_on_401(self):
        client, session = self.make_client(
            gets=[response({}), response(status=401), response({'ok': True})],
            posts=[token('TOKEN-1'), token('TOKEN-2')])

        client.get('products/1')
        self.assertEqual(client.get('products/2'), {'ok': True})

        self.assertEqual(session.post.call_count, 2)
        self.assertEqual(session.get.call_args.kwargs['headers']['Authorization'], 'Bearer TOKEN-2')

    def test_token_error_reports_oauth_hint_without_secret(self):
        client, _ = self.make_client(posts=[response(
            {'error': 'invalid_client', 'hint': 'Check the client credentials'}, status=401)])

        with self.assertRaises(PrestaShopError) as ctx:
            client.get('products/1')

        message = str(ctx.exception)
        self.assertIn('invalid_client', message)
        self.assertIn('Check the client credentials', message)
        self.assertNotIn('ACME-TEST-SECRET', message)

    def test_missing_scope_is_explained(self):
        client, _ = self.make_client(gets=[response({'detail': 'Invalid scope.'}, status=403)], posts=[token()])

        with self.assertRaisesMessage(PrestaShopError, 'category_read'):
            client.get('categories/1')

    def test_list_paginates_with_offset_and_limit(self):
        client, session = self.make_client(
            gets=[response({'items': [{'productId': 1}, {'productId': 2}], 'totalItems': 3}),
                  response({'items': [{'productId': 3}], 'totalItems': 3})],
            posts=[token()])

        self.assertEqual([p['productId'] for p in client.list('products')], [1, 2, 3])
        self.assertEqual(session.get.call_args_list[0].kwargs['params'], {'offset': 0, 'limit': 2})
        self.assertEqual(session.get.call_args_list[1].kwargs['params'], {'offset': 2, 'limit': 2})

    def test_list_accepts_plain_array(self):
        client, _ = self.make_client(gets=[response([{'imageId': 5}])], posts=[token()])
        self.assertEqual(list(client.list('products/1/images', paginate=False)), [{'imageId': 5}])

    def test_download_never_sends_the_token(self):
        client, session = self.make_client(
            gets=[response(content=b'\x89PNG', content_type='image/png')], posts=[])

        content, extension = client.download(HOST + '/img/p/1/1.png')

        self.assertEqual((content, extension), (b'\x89PNG', 'png'))
        self.assertNotIn('headers', session.get.call_args.kwargs)
        session.post.assert_not_called()

    def test_download_rejects_non_http_urls(self):
        client, _ = self.make_client()
        with self.assertRaises(PrestaShopError):
            client.download('file:///etc/passwd')


class LocalizedValueTests(SimpleTestCase):
    def test_locale_keyed_values(self):
        names = {'en-US': 'Shirt', 'fr-FR': 'Chemise'}
        self.assertEqual(lang_value(names, 'fr-FR'), 'Chemise')
        self.assertEqual(lang_value(names, None), 'Shirt')
        self.assertEqual(lang_value(names, 'de-DE'), 'Shirt')
        self.assertEqual(lang_value({}, 'en-US'), '')


class FakeAdminClient:
    CATEGORIES = {
        1: {'categoryId': 1, 'parentCategoryId': 0, 'names': {'en-US': 'Root'}},
        2: {'categoryId': 2, 'parentCategoryId': 1, 'names': {'en-US': 'Home'}},
        3: {'categoryId': 3, 'parentCategoryId': 2, 'names': {'en-US': 'Clothes'}},
        4: {'categoryId': 4, 'parentCategoryId': 3, 'names': {'en-US': 'Shirts', 'fr-FR': 'Chemises'}},
    }
    PRODUCTS = {
        7: {'productId': 7, 'type': 'standard', 'enabled': True, 'reference': 'ACME-TEST-001',
            'names': {'en-US': 'Test Shirt'}, 'descriptions': {'en-US': ''},
            'shortDescriptions': {'en-US': '<p>Short</p>'}, 'linkRewrites': {'en-US': 'test-shirt'},
            'priceTaxExcluded': '19.990000', 'quantity': 5,
            'categories': [{'categoryId': 2}, {'categoryId': 4}, {'categoryId': 3}], 'defaultCategoryId': 4},
        8: {'productId': 8, 'type': 'virtual', 'enabled': False, 'reference': '',
            'names': {'en-US': 'Gift card'}, 'priceTaxExcluded': 25, 'quantity': -2, 'categories': []},
    }
    IMAGES = {7: [{'imageId': 2, 'imageUrl': HOST + '/img/2.jpg', 'cover': False, 'position': 2},
                  {'imageId': 1, 'imageUrl': HOST + '/img/1.jpg', 'cover': True, 'position': 1}],
              8: []}

    def list(self, path, paginate=True):
        if path == 'categories':
            return iter([{'categoryId': cid} for cid in self.CATEGORIES])
        if path == 'products':
            return iter([{'productId': pid} for pid in self.PRODUCTS])
        if path.endswith('/images'):
            return iter(self.IMAGES[int(path.split('/')[1])])
        raise AssertionError(path)

    def get(self, path):
        kind, object_id = path.split('/')
        return (self.CATEGORIES if kind == 'categories' else self.PRODUCTS)[int(object_id)]

    def download(self, url):
        return b'img:' + url.encode(), 'jpg'


class AdminApiSourceTests(SimpleTestCase):
    def records(self, locale='en-US'):
        return {r['prestashop_id']: r for r in AdminApiSource(FakeAdminClient(), locale=locale).product_records()}

    def test_maps_product_details(self):
        record = self.records()[7]
        self.assertEqual(record['upc'], 'ACME-TEST-001')
        self.assertEqual(record['title'], 'Test Shirt')
        self.assertEqual(record['description'], '<p>Short</p>')
        self.assertEqual(record['slug'], 'test-shirt')
        self.assertEqual(record['price'], Decimal('19.99'))
        self.assertEqual(record['num_in_stock'], 5)
        self.assertTrue(record['is_public'])
        self.assertTrue(record['requires_shipping'])

    def test_category_tree_skips_root_and_shop_root(self):
        self.assertEqual(self.records()[7]['categories'], ['Clothes', 'Clothes > Shirts'])
        self.assertEqual(self.records('fr-FR')[7]['categories'], ['Clothes', 'Clothes > Chemises'])

    def test_unreadable_categories_are_skipped(self):
        # Some shops return HTTP 500 for the technical Root category (and possibly others).
        failing = {1, 3}

        class FailingClient(FakeAdminClient):
            def get(self, path):
                if path.startswith('categories/') and int(path.split('/')[1]) in failing:
                    raise PrestaShopError('GET {} failed with HTTP 500'.format(path))
                return super().get(path)

        with self.assertLogs('primzel.logger', level='WARNING') as logs:
            records = {r['prestashop_id']: r for r in AdminApiSource(FailingClient(), locale='en-US').product_records()}

        # Home (child of the unreadable Root) is still treated as the shop root; Shirts loses its
        # unreadable parent but is still imported.
        self.assertEqual(records[7]['categories'], ['Shirts'])
        self.assertIn('skipped 2 categories', '\n'.join(logs.output))

    def test_images_ordered_cover_first(self):
        self.assertEqual(self.records()[7]['image_ids'], [HOST + '/img/1.jpg', HOST + '/img/2.jpg'])

    def test_virtual_disabled_product_without_reference(self):
        record = self.records()[8]
        self.assertEqual(record['upc'], 'PS-8')
        self.assertFalse(record['is_public'])
        self.assertFalse(record['requires_shipping'])
        self.assertEqual(record['num_in_stock'], 0)
        self.assertEqual(record['price'], Decimal('25.00'))

    def test_image_download_uses_public_url(self):
        source = AdminApiSource(FakeAdminClient(), locale='en-US')
        record = self.records()[7]
        self.assertEqual(source.image(record, record['image_ids'][0]), (b'img:' + (HOST + '/img/1.jpg').encode(), 'jpg'))

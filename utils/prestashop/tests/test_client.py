from unittest import mock

from django.test import SimpleTestCase

from utils.prestashop.client import PrestaShopClient, PrestaShopError


def response(json_data=None, status=200, content=b'', content_type='application/json'):
    resp = mock.Mock(status_code=status, content=content, headers={'Content-Type': content_type})
    resp.json.return_value = json_data
    resp.ok = status < 400
    return resp


class ClientTests(SimpleTestCase):
    def make_client(self, *responses):
        session = mock.Mock()
        session.get.side_effect = list(responses)
        return PrestaShopClient('https://shop.example.test/', 'TEST-KEY', session=session, page_size=2), session

    def test_paginates_until_empty_page(self):
        client, session = self.make_client(
            response({'products': [{'id': 1}, {'id': 2}]}),
            response({'products': [{'id': 3}]}),
        )
        self.assertEqual([p['id'] for p in client.list('products')], [1, 2, 3])
        first_call = session.get.call_args_list[0]
        self.assertEqual(first_call.args[0], 'https://shop.example.test/api/products')
        self.assertEqual(first_call.kwargs['params']['limit'], '0,2')
        self.assertEqual(first_call.kwargs['params']['output_format'], 'JSON')
        self.assertEqual(session.get.call_args_list[1].kwargs['params']['limit'], '2,2')

    def test_empty_result_is_a_bare_list(self):
        client, _ = self.make_client(response([]))
        self.assertEqual(list(client.list('categories')), [])

    def test_uses_ws_key_as_basic_auth_username(self):
        client, session = self.make_client(response([]))
        list(client.list('categories'))
        self.assertEqual(session.get.call_args.kwargs['auth'], ('TEST-KEY', ''))

    def test_error_does_not_leak_key(self):
        client, _ = self.make_client(response({'errors': []}, status=401))
        with self.assertRaises(PrestaShopError) as ctx:
            list(client.list('products'))
        self.assertIn('401', str(ctx.exception))
        self.assertNotIn('TEST-KEY', str(ctx.exception))

    def test_product_image(self):
        client, session = self.make_client(response(content=b'\x89PNG', content_type='image/png'))
        content, extension = client.product_image(7, 11)
        self.assertEqual((content, extension), (b'\x89PNG', 'png'))
        self.assertEqual(session.get.call_args.args[0], 'https://shop.example.test/api/images/products/7/11')

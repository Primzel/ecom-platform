import json
from io import BytesIO
import shutil
import tempfile

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse
from django_tenants.test.client import TenantClient
from PIL import Image

from apps.dashboard.configurable_menu.tests.utils import (TenantTestCase, Menu, MenuItem, make_category, make_item, make_menu,
                                                          make_user)

NS = 'dashboard:configurable_menu:'


class ViewTestCase(TenantTestCase):
    def setUp(self):
        # Pages use {% static %}; the S3 manifest storage has no manifest in tests.
        static = override_settings(STORAGES={
            'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
            'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
        })
        static.enable()
        self.addCleanup(static.disable)
        self.client = TenantClient(self.tenant)
        self.staff = make_user('acme-test-staff', staff=True)
        self.menu = make_menu()

    def post_json(self, name, payload, *args, client=None):
        return (client or self.client).post(reverse(NS + name, args=args), data=json.dumps(payload),
                                            content_type='application/json')

    def version(self):
        self.menu.refresh_from_db()
        return self.menu.version


class AccessTests(ViewTestCase):
    def urls(self):
        item = make_item(self.menu)
        m, i = self.menu.pk, item.pk
        gets = [reverse(NS + 'menu-list'), reverse(NS + 'menu-editor', args=(m,)),
                reverse(NS + 'menu-tree', args=(m,)), reverse(NS + 'menu-preview', args=(m,)),
                reverse(NS + 'link-targets') + '?type=category']
        posts = [reverse(NS + 'menu-create'), reverse(NS + 'menu-update', args=(m,)),
                 reverse(NS + 'menu-delete', args=(m,)), reverse(NS + 'item-create', args=(m,)),
                 reverse(NS + 'item-update', args=(m, i)), reverse(NS + 'item-move', args=(m, i)),
                 reverse(NS + 'item-delete', args=(m, i)), reverse(NS + 'item-image', args=(m, i))]
        return gets, posts

    def test_non_staff_and_partner_dashboard_users_are_denied(self):
        gets, posts = self.urls()
        for user in (make_user('acme-test-customer'), make_user('acme-test-partner', partner_dashboard=True)):
            self.client.force_login(user)
            for url in gets:
                with self.subTest(user=user.username, url=url):
                    self.assertEqual(self.client.get(url).status_code, 403)
            for url in posts:
                with self.subTest(user=user.username, url=url):
                    self.assertEqual(self.client.post(url, '{}', content_type='application/json').status_code, 403)
        self.assertTrue(Menu.objects.filter(pk=self.menu.pk).exists())

    def test_anonymous_users_are_redirected_to_login(self):
        gets, _ = self.urls()
        self.client.logout()
        for url in gets:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 302)

    def test_staff_can_open_pages(self):
        self.client.force_login(self.staff)
        gets, _ = self.urls()
        for url in gets:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 200)

    def test_csrf_is_enforced(self):
        client = TenantClient(self.tenant, enforce_csrf_checks=True)
        client.force_login(self.staff)
        response = self.post_json('menu-create', {'title': 'ACME-TEST'}, client=client)
        self.assertEqual(response.status_code, 403)


class ApiTests(ViewTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.staff)

    def test_footer_menu_from_the_list(self):
        response = self.post_json('menu-update', {'make_footer': True}, self.menu.pk)
        self.assertEqual(response.json()['is_footer'], True)
        page = self.client.get(reverse(NS + 'menu-list'))
        self.assertContains(page, 'data-footer="1"')
        self.assertContains(page, 'data-action="unset-footer"')
        self.assertNotContains(page, 'data-action="make-primary"')
        self.assertEqual(self.post_json('menu-update', {'make_primary': True}, self.menu.pk).status_code, 400)

    def test_item_flow_create_update_move_delete(self):
        data = {'name': 'ACME-TEST A', 'link_type': 'url', 'link_url': '/a/', 'is_public': True,
                'open_in_new_tab': False}
        a = self.post_json('item-create', dict(data, version=self.version()), self.menu.pk).json()['item']['id']
        b = self.post_json('item-create', dict(data, name='ACME-TEST B', version=self.version()),
                           self.menu.pk).json()['item']['id']
        response = self.post_json('item-update', dict(data, name='ACME-TEST A2', version=self.version()),
                                  self.menu.pk, a)
        self.assertEqual(response.status_code, 200)
        response = self.post_json('item-move', {'version': self.version(), 'target_id': b,
                                                'position': 'first-child'}, self.menu.pk, a)
        self.assertEqual(response.status_code, 200)
        tree = self.client.get(reverse(NS + 'menu-tree', args=(self.menu.pk,))).json()
        self.assertEqual(tree['items'][0]['children'][0]['label'], 'ACME-TEST A2')
        response = self.post_json('item-delete', {'version': self.version()}, self.menu.pk, b)
        self.assertEqual(response.json(), {'deleted': 2})

    def test_errors_map_to_status_codes(self):
        item = make_item(self.menu)
        other_item = make_item(make_menu(title='ACME-TEST Other'))
        stale = self.post_json('item-update', {'version': 'stale', 'name': 'x'}, self.menu.pk, item.pk)
        self.assertEqual(stale.status_code, 409)
        invalid = self.post_json('item-update', {'version': self.version(), 'name': 'ACME-TEST', 'link_type': 'url',
                                                 'link_url': 'javascript:alert(1)', 'is_public': True},
                                 self.menu.pk, item.pk)
        self.assertEqual(invalid.status_code, 400)
        self.assertIn('link_url', invalid.json()['errors'])
        bad_move = self.post_json('item-move', {'version': self.version(), 'target_id': other_item.pk,
                                                'position': 'after'}, self.menu.pk, item.pk)
        self.assertEqual(bad_move.status_code, 400)
        other_menu = self.post_json('item-delete', {'version': self.version()}, self.menu.pk, other_item.pk)
        self.assertEqual(other_menu.status_code, 404)
        self.assertTrue(MenuItem.objects.filter(pk=other_item.pk).exists())
        not_json = self.client.post(reverse(NS + 'menu-create'), 'not json', content_type='application/json')
        self.assertEqual(not_json.status_code, 400)
        bad_id = self.post_json('item-move', {'version': self.version(), 'target_id': 'abc'}, self.menu.pk, item.pk)
        self.assertEqual(bad_id.status_code, 400)

    def test_menu_endpoints(self):
        created = self.post_json('menu-create', {'title': 'ACME-TEST New'}).json()
        self.assertEqual(created['url'], reverse(NS + 'menu-editor', args=(created['id'],)))
        self.post_json('menu-update', {'make_primary': True}, created['id'])
        self.assertTrue(Menu.objects.get(pk=created['id']).is_primary)
        self.assertEqual(self.post_json('menu-delete', {}, created['id']).status_code, 200)
        self.assertFalse(Menu.objects.filter(pk=created['id']).exists())

    def test_link_target_search_returns_public_objects_only_and_is_capped(self):
        make_category(name='ACME-TEST Hidden shirts', is_public=False)
        for number in range(25):
            make_category(name='ACME-TEST Shirts {:02d}'.format(number))
        url = reverse(NS + 'link-targets')
        results = self.client.get(url, {'type': 'category', 'q': 'shirts'}).json()['results']
        self.assertEqual(len(results), 20)
        self.assertNotIn('Hidden', ' '.join(r['text'] for r in results))
        self.assertEqual(self.client.get(url, {'type': 'nope'}).status_code, 400)

    def test_preview_renders_items_and_allows_same_origin_framing(self):
        make_item(self.menu, name='ACME-TEST Preview item')
        response = self.client.get(reverse(NS + 'menu-preview', args=(self.menu.pk,)))
        self.assertContains(response, 'ACME-TEST Preview item')
        self.assertEqual(response['X-Frame-Options'], 'SAMEORIGIN')

    def test_legacy_urls_redirect(self):
        response = self.client.get('/dashboard/partner-configurable-menu/')
        self.assertRedirects(response, reverse(NS + 'menu-list'), status_code=301)
        response = self.client.get('/dashboard/partner-configurable-menu/{}/menuitems'.format(self.menu.pk))
        self.assertRedirects(response, reverse(NS + 'menu-editor', args=(self.menu.pk,)), status_code=301)


def png_bytes():
    buffer = BytesIO()
    Image.new('RGB', (2, 2), 'white').save(buffer, 'PNG')
    return buffer.getvalue()

    def test_editor_explains_the_footer_rule_and_warns_when_too_deep(self):
        self.menu.make_footer()
        top = make_item(self.menu, name='ACME-TEST Top')
        child = make_item(self.menu, name='ACME-TEST Child', parent=top)
        page = self.client.get(reverse(NS + 'menu-editor', args=(self.menu.pk,)))
        self.assertContains(page, 'data-role="footer-hint"')
        self.assertNotContains(page, 'data-role="footer-too-deep"')
        make_item(self.menu, name='ACME-TEST Grandchild', parent=child)
        page = self.client.get(reverse(NS + 'menu-editor', args=(self.menu.pk,)))
        self.assertContains(page, 'data-role="footer-too-deep"')


class ImageUploadTests(ViewTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.staff)
        self.media_root = tempfile.mkdtemp()
        storage = override_settings(
            MEDIA_ROOT=self.media_root,
            STORAGES={
                'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
                'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
            },
        )
        storage.enable()
        self.addCleanup(storage.disable)
        self.addCleanup(shutil.rmtree, self.media_root, ignore_errors=True)
        self.item = make_item(self.menu)

    def upload(self, **data):
        return self.client.post(reverse(NS + 'item-image', args=(self.menu.pk, self.item.pk)),
                                dict({'version': self.version()}, **data))

    def test_upload_replace_and_remove_image(self):
        response = self.upload(image=SimpleUploadedFile('acme-test.png', png_bytes(), content_type='image/png'))
        self.assertEqual(response.status_code, 200)
        self.item.refresh_from_db()
        self.assertTrue(self.item.image.name.endswith('.png'))
        tree = self.client.get(reverse(NS + 'menu-tree', args=(self.menu.pk,))).json()
        self.assertTrue(tree['items'][0]['image_url'])

        response = self.upload(remove='1')
        self.assertEqual(response.status_code, 200)
        self.item.refresh_from_db()
        self.assertFalse(self.item.image)

    def test_rejects_files_that_are_not_images(self):
        response = self.upload(image=SimpleUploadedFile('acme-test.png', b'not an image', content_type='image/png'))
        self.assertEqual(response.status_code, 400)
        self.assertIn('image', response.json()['errors'])
        self.item.refresh_from_db()
        self.assertFalse(self.item.image)

    def test_requires_a_file_or_remove_and_a_current_version(self):
        self.assertEqual(self.upload().status_code, 400)
        stale = self.client.post(reverse(NS + 'item-image', args=(self.menu.pk, self.item.pk)),
                                 {'version': 'stale', 'remove': '1'})
        self.assertEqual(stale.status_code, 409)

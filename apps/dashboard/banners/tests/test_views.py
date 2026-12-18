import json

from django.urls import reverse
from django_tenants.test.client import TenantClient

from apps.dashboard.banners.tests.utils import (Banner, Slide, TenantTestCase, image_file, make_banner, make_slide,
                                                make_user)

NS = 'dashboard:dashboard_banners:'


class ViewTestCase(TenantTestCase):
    def setUp(self):
        super().setUp()
        self.client = TenantClient(self.tenant)
        self.staff = make_user('acme-test-staff', staff=True)
        self.banner = make_banner()

    def post_json(self, name, payload, *args, client=None):
        return (client or self.client).post(reverse(NS + name, args=args), data=json.dumps(payload),
                                            content_type='application/json')

    def version(self):
        self.banner.refresh_from_db()
        return self.banner.version


class AccessTests(ViewTestCase):
    def urls(self):
        slide = make_slide(self.banner)
        b, s = self.banner.pk, slide.pk
        gets = [reverse(NS + 'banner-list'), reverse(NS + 'banner-editor', args=(b,)),
                reverse(NS + 'slide-list', args=(b,)), reverse(NS + 'banner-preview', args=(b,)),
                '/dashboard/banners/{}/slide/'.format(b)]
        posts = [reverse(NS + 'banner-create'), reverse(NS + 'banner-update', args=(b,)),
                 reverse(NS + 'banner-delete', args=(b,)), reverse(NS + 'slide-list', args=(b,)),
                 reverse(NS + 'slide-reorder', args=(b,)), reverse(NS + 'slide-update', args=(b, s)),
                 reverse(NS + 'slide-image', args=(b, s)), reverse(NS + 'slide-delete', args=(b, s))]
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
                    self.assertEqual(self.client.post(url, data='{}', content_type='application/json').status_code,
                                     403)

    def test_anonymous_users_are_sent_to_login(self):
        gets, _ = self.urls()
        for url in gets:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 302)

    def test_csrf_is_enforced(self):
        client = TenantClient(self.tenant, enforce_csrf_checks=True)
        client.force_login(self.staff)
        self.assertEqual(self.post_json('banner-create', {'title': 'ACME-TEST'}, client=client).status_code, 403)


class PageTests(ViewTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.staff)

    def test_list_and_editor_pages(self):
        make_slide(self.banner, heading='ACME-TEST Heading')
        response = self.client.get(reverse(NS + 'banner-list'))
        self.assertContains(response, 'acme-test-banner')
        response = self.client.get(reverse(NS + 'banner-editor', args=(self.banner.pk,)))
        self.assertContains(response, 'id="banner-editor"')
        self.assertEqual(self.client.get(reverse(NS + 'banner-editor', args=(999999,))).status_code, 404)

    def test_editor_page_wires_urls_and_strings(self):
        response = self.client.get(reverse(NS + 'banner-editor', args=(self.banner.pk,)))
        b = self.banner.pk
        for url in (reverse(NS + 'slide-list', args=(b,)), reverse(NS + 'slide-reorder', args=(b,)),
                    reverse(NS + 'slide-update', args=(b, 0)), reverse(NS + 'slide-image', args=(b, 0)),
                    reverse(NS + 'slide-delete', args=(b, 0)), reverse(NS + 'banner-preview', args=(b,)),
                    reverse('dashboard:configurable_menu:link-targets')):
            with self.subTest(url=url):
                self.assertContains(response, '"{}"'.format(url))
        self.assertContains(response, 'id="banner-editor-strings"')
        self.assertContains(response, 'banners/banner-editor.js')
        self.assertContains(response, 'value="acme-test-banner"')

    def test_old_urls_redirect(self):
        b = self.banner.pk
        for old, new in (('/dashboard/banners/create/', reverse(NS + 'banner-list')),
                         ('/dashboard/banners/{}/slide/'.format(b), reverse(NS + 'banner-editor', args=(b,))),
                         ('/dashboard/banners/{}/slide/5/update'.format(b), reverse(NS + 'banner-editor', args=(b,))),
                         ('/dashboard/banners/{}/slide/5/delete/'.format(b),
                          reverse(NS + 'banner-editor', args=(b,)))):
            with self.subTest(old=old):
                self.assertRedirects(self.client.get(old), new, status_code=301, fetch_redirect_response=False)

    def test_preview_shows_slides_live_at_the_given_time(self):
        make_slide(self.banner, heading='ACME-TEST Now')
        make_slide(self.banner, heading='ACME-TEST Future', starts_at='2099-01-01T00:00')
        url = reverse(NS + 'banner-preview', args=(self.banner.pk,))
        response = self.client.get(url)
        self.assertContains(response, 'ACME-TEST Now')
        self.assertNotContains(response, 'ACME-TEST Future')
        self.assertEqual(response['X-Frame-Options'], 'SAMEORIGIN')
        response = self.client.get(url + '?at=2099-01-02T10:00')
        self.assertContains(response, 'ACME-TEST Future')
        self.assertEqual(self.client.get(url + '?at=not-a-date').status_code, 200)

    def test_list_page_shows_cards_with_counts_slug_and_placement(self):
        make_slide(self.banner)
        make_slide(self.banner, is_visible=False)
        make_banner('Main Banner')
        response = self.client.get(reverse(NS + 'banner-list'))
        self.assertContains(response, 'data-copy-scope')
        self.assertContains(response, 'value="acme-test-banner"')
        self.assertContains(response, '2 slides · 1 live')
        self.assertContains(response, 'Home page')
        self.assertContains(response, 'banners/banner-list.js')


class ApiTests(ViewTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.staff)

    def test_banner_create_rename_delete(self):
        response = self.post_json('banner-create', {'title': 'ACME-TEST New'})
        self.assertEqual(response.status_code, 200)
        banner = Banner.objects.get(pk=response.json()['id'])
        self.assertEqual(response.json()['url'], banner.get_absolute_url())
        self.assertEqual(self.post_json('banner-create', {'title': ''}).status_code, 400)
        self.assertEqual(self.post_json('banner-update', {'title': 'ACME-TEST R'}, banner.pk).json()['title'],
                         'ACME-TEST R')
        self.assertEqual(self.post_json('banner-delete', {}, banner.pk).json(), {'deleted_slides': 0})
        self.assertEqual(self.post_json('banner-delete', {}, banner.pk).status_code, 404)

    def test_slide_lifecycle(self):
        response = self.post_json('slide-list', {'version': self.version()}, self.banner.pk)
        slide_id = response.json()['slide']['id']
        data = self.client.get(reverse(NS + 'slide-list', args=(self.banner.pk,))).json()
        self.assertEqual(data['version'], self.version())
        self.assertEqual(data['slides'][0]['status'], 'no_image')
        response = self.post_json('slide-update', {'version': self.version(), 'heading': 'ACME-TEST H',
                                                   'is_visible': True, 'color': '#FFFFFF',
                                                   'text_color': '#222222'}, self.banner.pk, slide_id)
        self.assertEqual(response.status_code, 200, response.content)
        other = make_slide(self.banner)
        response = self.post_json('slide-reorder', {'version': self.version(), 'order': [other.pk, slide_id]},
                                  self.banner.pk)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.post_json('slide-reorder', {'version': self.version(), 'order': [other.pk]},
                                        self.banner.pk).status_code, 400)
        self.assertEqual(self.post_json('slide-delete', {'version': self.version()}, self.banner.pk,
                                        slide_id).status_code, 200)

    def test_stale_version_is_409_and_foreign_slide_is_404(self):
        slide = make_slide(self.banner)
        response = self.post_json('slide-delete', {'version': 'old'}, self.banner.pk, slide.pk)
        self.assertEqual(response.status_code, 409)
        other = make_banner('ACME-TEST Other')
        response = self.post_json('slide-delete', {'version': other.version}, other.pk, slide.pk)
        self.assertEqual(response.status_code, 404)

    def test_validation_errors_are_400_with_fields(self):
        slide = make_slide(self.banner)
        response = self.post_json('slide-update', {'version': self.version(), 'button_text': 'Shop',
                                                   'link_type': 'url', 'link_url': 'javascript:x',
                                                   'color': '#FFFFFF', 'text_color': '#222222'},
                                  self.banner.pk, slide.pk)
        self.assertEqual(response.status_code, 400)
        self.assertIn('link_url', response.json()['errors'])

    def test_image_upload_and_remove(self):
        slide = make_slide(self.banner, image=False)
        url = reverse(NS + 'slide-image', args=(self.banner.pk, slide.pk))
        response = self.client.post(url, {'version': self.version(), 'kind': 'desktop', 'file': image_file()})
        self.assertEqual(response.status_code, 200, response.content)
        slide.refresh_from_db()
        self.assertTrue(slide.image)
        response = self.client.post(url, {'version': self.version(), 'kind': 'desktop', 'remove': '1'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.post(url, {'version': self.version(), 'kind': 'desktop'}).status_code, 400)
        self.assertEqual(self.client.post(url, {'version': 'old', 'kind': 'desktop',
                                                'file': image_file()}).status_code, 409)
        self.assertEqual(Slide.objects.get(pk=slide.pk).image.name, '')

    def test_every_slide_mutation_returns_the_banners_new_version(self):
        response = self.post_json('slide-list', {'version': self.version()}, self.banner.pk)
        self.assertEqual(response.json()['version'], self.version())
        slide_id = response.json()['slide']['id']
        response = self.post_json('slide-update', {'version': self.version(), 'heading': 'ACME-TEST H',
                                                   'color': '#FFFFFF', 'text_color': '#222222'},
                                  self.banner.pk, slide_id)
        self.assertEqual(response.json()['version'], self.version())
        other = make_slide(self.banner)
        response = self.post_json('slide-reorder', {'version': self.version(), 'order': [other.pk, slide_id]},
                                  self.banner.pk)
        self.assertEqual(response.json()['version'], self.version())
        url = reverse(NS + 'slide-image', args=(self.banner.pk, slide_id))
        response = self.client.post(url, {'version': self.version(), 'kind': 'desktop', 'file': image_file()})
        self.assertEqual(response.json()['version'], self.version())
        response = self.post_json('slide-delete', {'version': self.version()}, self.banner.pk, slide_id)
        self.assertEqual(response.json()['version'], self.version())

    def test_two_quick_uploads_can_chain_on_the_returned_version(self):
        slide = make_slide(self.banner, image=False)
        url = reverse(NS + 'slide-image', args=(self.banner.pk, slide.pk))
        first = self.client.post(url, {'version': self.version(), 'kind': 'desktop', 'file': image_file()})
        second = self.client.post(url, {'version': first.json()['version'], 'kind': 'mobile',
                                        'file': image_file('acme-test-m.png')})
        self.assertEqual(second.status_code, 200, second.content)


class ImageEndpointTests(ViewTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.staff)

    def test_mobile_upload_succeeds(self):
        slide = make_slide(self.banner)
        url = reverse(NS + 'slide-image', args=(self.banner.pk, slide.pk))
        response = self.client.post(url, {'version': self.version(), 'kind': 'mobile', 'file': image_file()})
        self.assertEqual(response.status_code, 200, response.content)
        slide.refresh_from_db()
        self.assertTrue(slide.mobile_image)

    def test_slide_of_another_banner_is_404(self):
        other = make_banner('ACME-TEST Other')
        slide = make_slide(other)
        url = reverse(NS + 'slide-image', args=(self.banner.pk, slide.pk))
        response = self.client.post(url, {'version': self.version(), 'kind': 'desktop', 'file': image_file()})
        self.assertEqual(response.status_code, 404)

    def test_unknown_kind_is_400(self):
        slide = make_slide(self.banner)
        url = reverse(NS + 'slide-image', args=(self.banner.pk, slide.pk))
        response = self.client.post(url, {'version': self.version(), 'kind': 'tablet', 'file': image_file()})
        self.assertEqual(response.status_code, 400)
        self.assertIn('kind', response.json()['errors'])

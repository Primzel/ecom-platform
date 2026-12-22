"""The menus and banners seeders. Every value is obviously fake (ACME-TEST, example.test)."""
from django.contrib.flatpages.models import FlatPage
from django.utils import timezone
from oscar.core.loading import get_model

from apps.dashboard.banners.services import live_slides
from apps.dashboard.configurable_menu.services import build_nav_tree
from apps.sandbox import scenarios
from apps.sandbox.seeders import resolve
from apps.sandbox.tests.test_seed_command import SandboxTestCase, seed

Banner = get_model('banners', 'Banner')
Slide = get_model('banners', 'BannerImage')
Menu = get_model('configurable_menu', 'PartnerConfigurableMenu')
MenuItem = get_model('configurable_menu', 'PartnerConfigurableMenuItem')

MAIN_MENU = 'ACME-TEST Main menu'
HOME_SLIDER = 'ACME-TEST Home slider'


def labels(tree):
    return [node['label'] for node in tree]


def counts():
    return {'menus': Menu.objects.count(), 'items': MenuItem.objects.count(), 'banners': Banner.objects.count(),
            'slides': Slide.objects.count(), 'pages': FlatPage.objects.count()}


def image_names():
    return (sorted(MenuItem.objects.exclude(image='').values_list('image', flat=True)),
            sorted(Slide.objects.exclude(image='').values_list('image', flat=True)),
            sorted(Slide.objects.exclude(mobile_image='').values_list('mobile_image', flat=True)))


class MenuSeedTests(SandboxTestCase):
    def test_dependencies(self):
        self.assertEqual([s.name for s in resolve(['menus'])], ['site', 'catalogue', 'menus'])
        self.assertEqual([s.name for s in resolve(['banners'])], ['catalogue', 'banners'])

    def test_main_menu_is_primary_and_storefront_shows_only_working_items(self):
        output = seed('--only', 'menus')
        menu = Menu.objects.get(title=MAIN_MENU)
        self.assertTrue(menu.is_primary)
        self.assertFalse(Menu.objects.get(title='ACME-TEST Secondary menu').is_primary)
        self.assertIn(MAIN_MENU, output)

        tree = build_nav_tree(menu)
        self.assertEqual(labels(tree), ['Clothing', 'Grocery', 'Help', scenarios.XSS_TEXT[:255],
                                        scenarios.LONG_TEXT[:150]])
        clothing = tree[0]
        self.assertTrue(clothing['image'])
        self.assertEqual(labels(clothing['children']), ['Hoodies', 'T-Shirts'])
        self.assertEqual(labels(clothing['children'][0]['children']), ['ACME-TEST Hoodie'])
        help_children = tree[2]['children']
        self.assertEqual(labels(help_children), ['About', 'External (new tab)'])
        self.assertEqual(help_children[0]['url'], '/acme-test/about/')
        self.assertTrue(help_children[1]['new_tab'])
        # Hidden, broken and XSS rows exist in the editor even though the storefront skips them.
        self.assertTrue(MenuItem.objects.filter(patner_menu=menu, name='Hidden item', is_public=False).exists())
        self.assertTrue(MenuItem.objects.filter(patner_menu=menu, name='Child of hidden item').exists())
        self.assertTrue(MenuItem.objects.filter(patner_menu=menu, name='Broken: private product').exists())
        self.assertEqual(max(MenuItem.objects.filter(patner_menu=menu).values_list('depth', flat=True)),
                         MenuItem.MAX_DEPTH)

    def test_flat_page_is_attached_to_the_store_site(self):
        seed('--only', 'menus')
        page = FlatPage.objects.get(url='/acme-test/about/')
        self.assertTrue(page.sites.filter(domain=self.domain.domain).exists())

    def test_store_primary_menu_is_left_alone(self):
        own = Menu.objects.create(title='Store menu', is_primary=True)
        output = seed('--only', 'menus')
        own.refresh_from_db()
        self.assertTrue(own.is_primary)
        self.assertFalse(Menu.objects.get(title=MAIN_MENU).is_primary)
        self.assertIn('not primary', output)

    def test_minimal_profile(self):
        seed('--profile', 'minimal', '--only', 'menus')
        tree = build_nav_tree(Menu.objects.get(title=MAIN_MENU))
        self.assertEqual(labels(tree), ['Clothing', 'Grocery'])
        self.assertFalse(Menu.objects.filter(title='ACME-TEST Secondary menu').exists())
        self.assertFalse(MenuItem.objects.filter(name='T-Shirts').exists())


class BannerSeedTests(SandboxTestCase):
    def test_home_slider_takes_the_theme_slug_and_shows_only_live_slides(self):
        output = seed('--only', 'banners')
        banner = Banner.objects.get(title=HOME_SLIDER)
        self.assertEqual(banner.slug, 'main-banner')
        self.assertIn(HOME_SLIDER, output)
        spec = next(b for b in scenarios.BANNERS if b['title'] == HOME_SLIDER)
        self.assertEqual(banner.images.count(), len(spec['slides']))

        live = live_slides(banner, timezone.now())
        headings = [slide['heading'] for slide in live]
        self.assertEqual(headings, [s['heading'][:120] for s in spec['slides'] if s['expect_live']])
        first = live[0]
        self.assertTrue(first['mobile_image_url'])
        self.assertTrue(first['url'])
        broken = next(slide for slide in live if slide['heading'] == 'Broken link')
        self.assertIsNone(broken['url'])
        self.assertEqual(Banner.objects.get(title='ACME-TEST Unplaced banner').slug, 'acme-test-unplaced')

    def test_store_main_banner_is_left_alone(self):
        own = Banner.objects.create(title='Store slider', slug='main-banner')
        output = seed('--only', 'banners')
        own.refresh_from_db()
        self.assertEqual(own.slug, 'main-banner')
        self.assertEqual(Banner.objects.get(title=HOME_SLIDER).slug, 'acme-test-main-banner')
        self.assertIn('slug taken', output)

    def test_minimal_profile(self):
        seed('--profile', 'minimal', '--only', 'banners')
        banner = Banner.objects.get(title=HOME_SLIDER)
        self.assertEqual(len(live_slides(banner, timezone.now())), 1)
        self.assertFalse(Banner.objects.filter(title='ACME-TEST Unplaced banner').exists())


class IdempotenceAndResetTests(SandboxTestCase):
    def test_second_run_changes_nothing(self):
        seed('--only', 'menus,banners')
        first, files = counts(), image_names()
        seed('--only', 'menus,banners')
        self.assertEqual(counts(), first)
        self.assertEqual(image_names(), files)

    def test_reset_deletes_only_seeded_rows(self):
        own_menu = Menu.objects.create(title='Store menu')
        own_banner = Banner.objects.create(title='Store slider')
        own_page = FlatPage.objects.create(url='/store-page/', title='Store page')
        seed('--only', 'menus,banners')
        output = seed('--only', 'menus,banners', '--reset', '--yes')
        self.assertIn('menus', output)
        # Reset then re-seeds, so the seeded rows are back; the store's own rows were never touched.
        self.assertTrue(Menu.objects.filter(pk=own_menu.pk).exists())
        self.assertTrue(Banner.objects.filter(pk=own_banner.pk).exists())
        self.assertTrue(FlatPage.objects.filter(pk=own_page.pk).exists())

        from apps.sandbox.seeders.banners import BannersSeeder
        from apps.sandbox.seeders.base import Context
        from apps.sandbox.seeders.menus import MenusSeeder
        MenusSeeder().reset(Context())
        BannersSeeder().reset(Context())
        self.assertEqual(list(Menu.objects.values_list('title', flat=True)), ['Store menu'])
        self.assertEqual(list(Banner.objects.values_list('title', flat=True)), ['Store slider'])
        self.assertEqual(list(FlatPage.objects.values_list('url', flat=True)), ['/store-page/'])
        self.assertFalse(MenuItem.objects.exists())

    def test_minimal_rows_point_at_minimal_targets(self):
        minimal_categories = {spec['path'][i] for spec in scenarios.CATEGORIES if spec.get('minimal')
                              for i in range(1, len(spec['path']))}
        minimal_products = {s['upc'] for s in scenarios.STANDALONE + scenarios.PARENTS if s.get('minimal')}

        def check(link):
            if link is None:
                return
            kind, key = link
            if kind == 'category':
                self.assertIn(key, minimal_categories)
            elif kind == 'product':
                self.assertIn(key, minimal_products)
            elif kind == 'page':
                self.assertTrue(any(p['url'] == key and p.get('minimal') for p in scenarios.FLAT_PAGES), key)

        def walk(items):
            for item in items:
                if item.get('minimal'):
                    check(item.get('link'))
                    walk(item.get('children', []))

        for menu in scenarios.MENUS:
            if menu.get('minimal'):
                walk(menu['items'])
        for banner in scenarios.BANNERS:
            if banner.get('minimal'):
                for slide in banner['slides']:
                    if slide.get('minimal'):
                        check(slide.get('link'))

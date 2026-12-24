from unittest import mock

from django.core.cache import cache
from django.db import connection
from django.template import Context, Template
from django_tenants.utils import get_public_schema_name

from apps.dashboard.configurable_menu import services
from apps.dashboard.configurable_menu.templatetags import menu_tags
from apps.dashboard.configurable_menu.tests.utils import TenantTestCase, MenuItem, make_item, make_menu, make_user


class MenuTreeTagTests(TenantTestCase):
    def setUp(self):
        cache.clear()
        self.user = make_user('acme-test-staff', staff=True)

    def test_no_primary_menu_gives_empty_list(self):
        make_item(make_menu())
        self.assertEqual(menu_tags.menu_tree(), [])

    def test_returns_nested_tree_of_the_primary_menu(self):
        make_item(make_menu(title='ACME-TEST Not primary'), name='ACME-TEST Elsewhere')
        menu = make_menu(primary=True)
        parent = make_item(menu, name='ACME-TEST Parent')
        make_item(menu, name='ACME-TEST Child', parent=parent)
        tree = menu_tags.menu_tree()
        self.assertEqual([n['label'] for n in tree], ['ACME-TEST Parent'])
        self.assertEqual([n['label'] for n in tree[0]['children']], ['ACME-TEST Child'])

    def test_cache_key_includes_the_tenant_schema(self):
        menu = make_menu(primary=True)
        self.assertEqual(menu_tags.primary_menu_cache_key(menu),
                         'menus:{}:primary:{}'.format(connection.schema_name, menu.version))

    def test_tree_is_cached_until_the_menu_changes(self):
        menu = make_menu(primary=True)
        make_item(menu, name='ACME-TEST First')
        with mock.patch.object(menu_tags, 'build_nav_tree', wraps=services.build_nav_tree) as build:
            menu_tags.menu_tree()
            menu_tags.menu_tree()
            self.assertEqual(build.call_count, 1)
            menu.refresh_from_db()
            services.create_item(menu.pk, menu.version, {'name': 'ACME-TEST Second', 'link_type': 'url',
                                                         'link_url': '/acme-test/2/', 'is_public': True}, self.user)
            labels = [n['label'] for n in menu_tags.menu_tree()]
            self.assertEqual(build.call_count, 2)
        self.assertEqual(labels, ['ACME-TEST First', 'ACME-TEST Second'])


class NavPartialTests(TenantTestCase):
    def render(self, menu_items):
        template = Template("{% include 'oscar/partials/configurable_menu_nav.html' %}")
        return template.render(Context({'menu_items': menu_items}))

    def test_escapes_labels_and_urls_and_marks_new_tab_links(self):
        html = self.render([{'label': '<b>ACME-TEST</b>', 'url': '/acme-test/?a=1&b="x"', 'new_tab': True,
                             'children': []}])
        self.assertIn('&lt;b&gt;ACME-TEST&lt;/b&gt;', html)
        self.assertIn('&amp;b=&quot;x&quot;', html)
        self.assertIn('target="_blank" rel="noopener"', html)

    def test_renders_three_levels(self):
        html = self.render([{'label': 'ACME-TEST L1', 'url': '/1/', 'new_tab': False, 'children': [
            {'label': 'ACME-TEST L2', 'url': '/2/', 'new_tab': False, 'children': [
                {'label': 'ACME-TEST L3', 'url': '/3/', 'new_tab': False, 'children': []}]}]}])
        for label in ('ACME-TEST L1', 'ACME-TEST L2', 'ACME-TEST L3'):
            self.assertIn(label, html)
        self.assertIn('dropdown-menu', html)


class EggsThemeTests(TenantTestCase):
    """The eggs theme renders the primary menu as a 3-column "Departments" mega-menu."""
    TEMPLATE = 'templates/eggs/templates/oscar/partials/nav_primary.html'

    def setUp(self):
        cache.clear()

    def test_menu_rows_filter_splits_into_rows(self):
        self.assertEqual(menu_tags.menu_rows([1, 2, 3, 4, 5, 6, 7], 3), [[1, 2, 3], [4, 5, 6], [7]])
        self.assertEqual(menu_tags.menu_rows([], 3), [])
        self.assertEqual(menu_tags.menu_rows(None, 3), [])

    def test_nav_tree_nodes_carry_the_item_image(self):
        menu = make_menu(primary=True)
        item = make_item(menu, name='ACME-TEST Department')
        MenuItem.objects.filter(pk=item.pk).update(image='categories/acme-test.jpg')
        self.assertEqual(services.build_nav_tree(menu)[0]['image'], 'categories/acme-test.jpg')
        make_item(menu, name='ACME-TEST No image')
        self.assertIsNone(services.build_nav_tree(menu)[1]['image'])

    def test_eggs_template_renders_departments_with_children_and_links(self):
        menu = make_menu(primary=True)
        department = make_item(menu, name='ACME-TEST Department', link_url='/acme-test/dept/')
        child = make_item(menu, name='ACME-TEST Child', parent=department, link_url='/acme-test/child/')
        make_item(menu, name='ACME-TEST Grandchild', parent=child, link_url='/acme-test/grandchild/')
        make_item(menu, name='ACME-TEST Hidden', parent=department, is_public=False)
        with open(self.TEMPLATE) as source:
            html = Template(source.read()).render(Context({}))
        for expected in ('href="/acme-test/dept/"', 'ACME-TEST Department', 'href="/acme-test/child/"',
                         'href="/acme-test/grandchild/"'):
            self.assertIn(expected, html)
        self.assertNotIn('ACME-TEST Hidden', html)


EMPTY_FOOTER = {'columns': [], 'links': []}


class FooterMenuTreeTagTests(TenantTestCase):
    def setUp(self):
        cache.clear()
        self.user = make_user('acme-test-staff', staff=True)

    def footer_menu(self):
        menu = make_menu(title='ACME-TEST Footer')
        menu.make_footer()
        return menu

    def test_no_footer_menu_gives_nothing(self):
        make_item(make_menu(title='ACME-TEST Primary', primary=True))
        self.assertEqual(menu_tags.footer_menu_tree(), EMPTY_FOOTER)

    def test_items_with_children_are_columns_and_leaves_are_links(self):
        menu = self.footer_menu()
        shop = make_item(menu, name='ACME-TEST Shop')
        eggs = make_item(menu, name='ACME-TEST Eggs', parent=shop)
        make_item(menu, name='ACME-TEST Too deep', parent=eggs)
        make_item(menu, name='ACME-TEST Privacy', link_url='/acme-test/privacy/')
        tree = menu_tags.footer_menu_tree()
        self.assertEqual([c['label'] for c in tree['columns']], ['ACME-TEST Shop'])
        self.assertEqual([l['label'] for l in tree['columns'][0]['children']], ['ACME-TEST Eggs'])
        self.assertEqual(tree['columns'][0]['children'][0]['children'], [])
        self.assertEqual([(l['label'], l['url']) for l in tree['links']],
                         [('ACME-TEST Privacy', '/acme-test/privacy/')])

    def test_public_schema_has_no_footer_menu_and_no_queries(self):
        self.footer_menu()
        with mock.patch.object(menu_tags, 'connection', mock.Mock(schema_name=get_public_schema_name())):
            with self.assertNumQueries(0):
                self.assertEqual(menu_tags.footer_menu_tree(), {'columns': [], 'links': []})

    def test_cache_key_includes_schema_and_version(self):
        menu = self.footer_menu()
        self.assertEqual(menu_tags.footer_menu_cache_key(menu),
                         'menus:{}:footer:{}'.format(connection.schema_name, menu.version))

    def test_tree_is_cached_until_the_menu_changes(self):
        menu = self.footer_menu()
        make_item(menu, name='ACME-TEST First')
        menu.touch()
        with mock.patch.object(menu_tags, 'build_footer_tree', wraps=services.build_footer_tree) as build:
            menu_tags.footer_menu_tree()
            menu_tags.footer_menu_tree()
            self.assertEqual(build.call_count, 1)
            menu.refresh_from_db()
            services.create_item(menu.pk, menu.version, {'name': 'ACME-TEST Second', 'link_type': 'url',
                                                         'link_url': '/acme-test/2/', 'is_public': True}, self.user)
            links = [l['label'] for l in menu_tags.footer_menu_tree()['links']]
            self.assertEqual(build.call_count, 2)
        self.assertEqual(links, ['ACME-TEST First', 'ACME-TEST Second'])

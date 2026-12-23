from unittest import mock

from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, connection

from apps.dashboard.configurable_menu import services
from apps.dashboard.configurable_menu.tests.utils import (TenantTestCase, Menu, MenuItem, make_category, make_item, make_menu,
                                                          make_user)


def item_data(**overrides):
    data = {'name': 'ACME-TEST Item', 'link_type': 'url', 'link_url': '/acme-test/', 'is_public': True,
            'open_in_new_tab': False}
    data.update(overrides)
    return data


class ServiceTestCase(TenantTestCase):
    def setUp(self):
        self.user = make_user('acme-test-staff', staff=True)
        self.menu = make_menu()

    def version(self):
        self.menu.refresh_from_db()
        return self.menu.version

    def labels(self, nodes):
        return [(n['label'], self.labels(n['children'])) if n['children'] else n['label'] for n in nodes]

    def tree(self):
        return self.labels(services.serialize_tree(Menu.objects.get(pk=self.menu.pk))['items'])


class ItemServiceTests(ServiceTestCase):
    def test_create_root_and_child_items_and_bump_version(self):
        before = self.version()
        root = services.create_item(self.menu.pk, before, item_data(name='ACME-TEST A'), self.user)
        services.create_item(self.menu.pk, self.version(), item_data(name='ACME-TEST A1'), self.user, parent_id=root.pk)
        self.assertEqual(self.tree(), [('ACME-TEST A', ['ACME-TEST A1'])])
        self.assertNotEqual(self.version(), before)

    def test_create_rejects_invalid_data(self):
        with self.assertRaises(services.InvalidData) as ctx:
            services.create_item(self.menu.pk, self.version(), item_data(link_url='javascript:alert(1)'), self.user)
        self.assertIn('link_url', ctx.exception.errors)

    def test_create_beyond_max_depth_is_rejected(self):
        level1 = make_item(self.menu)
        level3 = make_item(self.menu, parent=make_item(self.menu, parent=level1))
        with self.assertRaises(services.MoveError):
            services.create_item(self.menu.pk, self.version(), item_data(), self.user, parent_id=level3.pk)

    def test_stale_or_missing_version_is_rejected(self):
        for version in ('2000-01-01T00:00:00+00:00', None):
            with self.subTest(version=version), self.assertRaises(services.StaleMenuError):
                services.create_item(self.menu.pk, version, item_data(), self.user)

    def test_update_item(self):
        item = make_item(self.menu)
        services.update_item(self.menu.pk, item.pk, self.version(), item_data(name='ACME-TEST Renamed',
                                                                              is_public=False), self.user)
        item.refresh_from_db()
        self.assertEqual((item.name, item.is_public), ('ACME-TEST Renamed', False))

    def test_move_positions(self):
        a, b, c = (make_item(self.menu, name='ACME-TEST ' + n) for n in 'ABC')
        services.move_item(self.menu.pk, c.pk, self.version(), a.pk, 'before', self.user)
        self.assertEqual(self.tree(), ['ACME-TEST C', 'ACME-TEST A', 'ACME-TEST B'])
        services.move_item(self.menu.pk, c.pk, self.version(), b.pk, 'after', self.user)
        self.assertEqual(self.tree(), ['ACME-TEST A', 'ACME-TEST B', 'ACME-TEST C'])
        services.move_item(self.menu.pk, a.pk, self.version(), b.pk, 'first-child', self.user)
        self.assertEqual(self.tree(), [('ACME-TEST B', ['ACME-TEST A']), 'ACME-TEST C'])
        services.move_item(self.menu.pk, c.pk, self.version(), b.pk, 'last-child', self.user)
        self.assertEqual(self.tree(), [('ACME-TEST B', ['ACME-TEST A', 'ACME-TEST C'])])
        services.move_item(self.menu.pk, a.pk, self.version(), None, None, self.user)
        self.assertEqual(self.tree(), [('ACME-TEST B', ['ACME-TEST C']), 'ACME-TEST A'])

    def test_move_rejects_other_menu_own_subtree_and_depth(self):
        a = make_item(self.menu, name='ACME-TEST A')
        a1 = make_item(self.menu, name='ACME-TEST A1', parent=a)
        make_item(self.menu, name='ACME-TEST A2', parent=a1)
        b = make_item(self.menu, name='ACME-TEST B')
        b1 = make_item(self.menu, name='ACME-TEST B1', parent=b)
        other = make_item(make_menu(title='ACME-TEST Other'))
        rejected = [
            (a.pk, other.pk, 'after'),        # other menu
            (a.pk, a1.pk, 'last-child'),      # own subtree
            (a.pk, a.pk, 'after'),            # itself
            (a.pk, b1.pk, 'last-child'),      # depth 3 + subtree of 2 levels
            (b.pk, a1.pk, 'last-child'),      # depth 3 + subtree of 1 level
            (b.pk, a.pk, 'sideways'),         # unknown position
        ]
        for item_id, target_id, position in rejected:
            with self.subTest(target=target_id, position=position), self.assertRaises(services.MoveError):
                services.move_item(self.menu.pk, item_id, self.version(), target_id, position, self.user)
        services.move_item(self.menu.pk, b1.pk, self.version(), a1.pk, 'last-child', self.user)  # depth 3: ok

    def test_delete_item_returns_subtree_count(self):
        root = make_item(self.menu)
        make_item(self.menu, parent=make_item(self.menu, parent=root))
        self.assertEqual(services.delete_item(self.menu.pk, root.pk, self.version(), self.user), 3)
        self.assertFalse(MenuItem.objects.filter(patner_menu=self.menu).exists())

    def test_items_of_another_menu_are_not_found(self):
        other_item = make_item(make_menu(title='ACME-TEST Other'))
        with self.assertRaises(MenuItem.DoesNotExist):
            services.update_item(self.menu.pk, other_item.pk, self.version(), item_data(), self.user)
        with self.assertRaises(MenuItem.DoesNotExist):
            services.delete_item(self.menu.pk, other_item.pk, self.version(), self.user)

    def test_mutations_write_audit_lines_without_content(self):
        with self.assertLogs('primzel.audit', level='INFO') as logs:
            item = services.create_item(self.menu.pk, self.version(), item_data(name='ACME-TEST Secret label'),
                                        self.user)
        line = logs.output[0]
        for expected in ('action=item_created', 'menu_id={}'.format(self.menu.pk), 'item_id={}'.format(item.pk),
                         'user_id={}'.format(self.user.pk), 'schema={}'.format(connection.schema_name)):
            self.assertIn(expected, line)
        self.assertNotIn('Secret', line)
        self.assertNotIn('/acme-test/', line)


class TreeTests(ServiceTestCase):
    def test_serialize_tree_fields(self):
        hidden_category = make_category(is_public=False)
        item = make_item(self.menu, name='ACME-TEST Broken', link_type='category', link_category=hidden_category,
                         open_in_new_tab=True)
        node = services.serialize_tree(self.menu)['items'][0]
        self.assertEqual(node['id'], item.pk)
        self.assertEqual(node['target_id'], hidden_category.pk)
        self.assertEqual(node['target_label'], hidden_category.full_name)
        self.assertTrue(node['broken'])
        self.assertIsNone(node['url'])
        self.assertTrue(node['new_tab'])
        self.assertEqual(services.serialize_tree(self.menu)['version'], self.version())

    def test_build_nav_tree_drops_hidden_and_broken_items_with_their_children(self):
        shown = make_item(self.menu, name='ACME-TEST Shown')
        make_item(self.menu, name='ACME-TEST Child', parent=shown)
        hidden = make_item(self.menu, name='ACME-TEST Hidden', is_public=False)
        make_item(self.menu, name='ACME-TEST Under hidden', parent=hidden)
        make_item(self.menu, name='ACME-TEST Broken', link_type='category',
                  link_category=make_category(is_public=False))
        make_item(self.menu, name='ACME-TEST Last')

        tree = services.build_nav_tree(self.menu)

        self.assertEqual([n['label'] for n in tree], ['ACME-TEST Shown', 'ACME-TEST Last'])
        self.assertEqual([n['label'] for n in tree[0]['children']], ['ACME-TEST Child'])
        self.assertEqual(tree[0]['url'], '/acme-test/')


class MenuServiceTests(ServiceTestCase):
    def test_create_rename_make_primary_and_delete_menu(self):
        menu = services.create_menu({'title': 'ACME-TEST New'}, self.user)
        services.update_menu(menu.pk, {'title': 'ACME-TEST Renamed', 'make_primary': True}, self.user)
        menu.refresh_from_db()
        self.assertEqual((menu.title, menu.is_primary), ('ACME-TEST Renamed', True))
        make_item(menu)
        self.assertEqual(services.delete_menu(menu.pk, self.user), 1)
        self.assertFalse(Menu.objects.filter(pk=menu.pk).exists())

    def test_invalid_menu_title(self):
        with self.assertRaises(services.InvalidData) as ctx:
            services.create_menu({'title': ''}, self.user)
        self.assertIn('title', ctx.exception.errors)


class LongLabelTests(ServiceTestCase):
    def test_editor_saves_a_long_unicode_label(self):
        name = ('ACME-TEST ' + '日本語 ' * 80)[:255]
        item = services.create_item(self.menu.pk, self.version(), item_data(name=name), self.user)
        item.refresh_from_db()
        self.assertEqual(item.name, name)
        self.assertLessEqual(len(item.slug), MenuItem._meta.get_field('slug').max_length)


class FooterMenuServiceTests(ServiceTestCase):
    def test_set_and_clear_the_footer_menu(self):
        menu = make_menu(title='ACME-TEST Footer')
        services.update_menu(menu.pk, {'make_footer': True}, self.user)
        menu.refresh_from_db()
        self.assertTrue(menu.is_footer)
        services.update_menu(menu.pk, {'make_footer': False}, self.user)
        menu.refresh_from_db()
        self.assertFalse(menu.is_footer)

    def test_primary_and_footer_stay_separate(self):
        primary = make_menu(title='ACME-TEST Primary')
        primary.make_primary()
        with self.assertRaises(services.ActionError):
            services.update_menu(primary.pk, {'make_footer': True}, self.user)
        footer = make_menu(title='ACME-TEST Footer')
        footer.make_footer()
        # A refused request must not log a rename that was rolled back.
        with self.assertNoLogs('primzel.audit', 'INFO'):
            with self.assertRaises(services.ActionError):
                services.update_menu(footer.pk, {'title': 'ACME-TEST Renamed', 'make_primary': True}, self.user)
        footer.refresh_from_db()
        # The whole request is refused: the rename is rolled back too.
        self.assertEqual((footer.title, footer.is_primary, footer.is_footer), ('ACME-TEST Footer', False, True))

    def test_primary_and_footer_in_one_request_is_refused_cleanly(self):
        menu = make_menu(title='ACME-TEST Both')
        with self.assertNoLogs('primzel.audit', 'INFO'):
            with self.assertRaises(services.ActionError):
                services.update_menu(menu.pk, {'make_primary': True, 'make_footer': True}, self.user)
        menu.refresh_from_db()
        self.assertEqual((menu.is_primary, menu.is_footer), (False, False))

    def test_make_footer_must_be_true_or_false(self):
        with self.assertRaises(services.InvalidData) as ctx:
            services.update_menu(self.menu.pk, {'make_footer': 'yes'}, self.user)
        self.assertIn('make_footer', ctx.exception.errors)

    def test_footer_changes_are_audited_with_ids_only(self):
        menu = make_menu(title='ACME-TEST Footer')
        with self.assertLogs('primzel.audit', 'INFO') as logs, self.captureOnCommitCallbacks(execute=True):
            services.update_menu(menu.pk, {'make_footer': True}, self.user)
        self.assertIn('action=menu_set_footer menu_id={}'.format(menu.pk), logs.output[0])
        self.assertNotIn('ACME-TEST Footer', logs.output[0])


class MenuStaffCheckTests(ServiceTestCase):
    def denied_users(self):
        inactive = make_user('acme-test-inactive', staff=True)
        inactive.is_active = False
        inactive.save()
        return [None, AnonymousUser(), make_user('acme-test-customer'), inactive]

    def test_update_menu_denies_everyone_but_active_staff(self):
        menu = make_menu(title='ACME-TEST Footer')
        for user in self.denied_users():
            with self.subTest(user=user):
                with self.assertRaises(PermissionDenied):
                    services.update_menu(menu.pk, {'make_footer': True}, user)
        menu.refresh_from_db()
        self.assertFalse(menu.is_footer)

    def test_create_menu_denies_everyone_but_active_staff(self):
        before = Menu.objects.count()
        for user in self.denied_users():
            with self.subTest(user=user):
                with self.assertRaises(PermissionDenied):
                    services.create_menu({'title': 'ACME-TEST Nope'}, user)
        self.assertEqual(Menu.objects.count(), before)

    def test_every_other_write_is_denied_too(self):
        item = make_item(self.menu)
        version = self.version()
        calls = [lambda u: services.delete_menu(self.menu.pk, u),
                 lambda u: services.create_item(self.menu.pk, version, item_data(), u),
                 lambda u: services.update_item(self.menu.pk, item.pk, version, item_data(), u),
                 lambda u: services.move_item(self.menu.pk, item.pk, version, None, None, u),
                 lambda u: services.delete_item(self.menu.pk, item.pk, version, u),
                 lambda u: services.set_item_image(self.menu.pk, item.pk, version, None, u)]
        users = self.denied_users()
        for call in calls:
            for user in users:
                with self.subTest(user=user):
                    with self.assertRaises(PermissionDenied):
                        call(user)
        self.assertTrue(Menu.objects.filter(pk=self.menu.pk).exists())
        self.assertTrue(MenuItem.objects.filter(pk=item.pk).exists())


class MenuAuditAndConflictTests(ServiceTestCase):
    def test_update_menu_audits_only_after_commit(self):
        menu = make_menu(title='ACME-TEST Footer')
        with self.captureOnCommitCallbacks(execute=False) as callbacks:
            services.update_menu(menu.pk, {'make_footer': True}, self.user)
        self.assertEqual(len(callbacks), 1)
        with self.assertNoLogs('primzel.audit', 'INFO'):
            pass  # nothing was logged while the transaction was still open
        with self.assertLogs('primzel.audit', 'INFO') as logs:
            callbacks[0]()
        self.assertIn('action=menu_set_footer', logs.output[0])

    def test_a_rolled_back_update_menu_logs_nothing(self):
        menu = make_menu(title='ACME-TEST Footer')
        with self.assertNoLogs('primzel.audit', 'INFO'):
            with self.captureOnCommitCallbacks(execute=True):
                with mock.patch.object(Menu, 'make_footer', side_effect=IntegrityError):
                    with self.assertRaises(services.ConflictError):
                        services.update_menu(menu.pk, {'title': 'ACME-TEST Renamed', 'make_footer': True},
                                             self.user)
        menu.refresh_from_db()
        self.assertEqual(menu.title, 'ACME-TEST Footer')

    def test_a_concurrent_footer_change_is_a_conflict_not_a_server_error(self):
        menu = make_menu(title='ACME-TEST Footer')
        with mock.patch.object(Menu, 'make_footer', side_effect=IntegrityError):
            with self.assertRaises(services.ConflictError):
                services.update_menu(menu.pk, {'make_footer': True}, self.user)
        with mock.patch.object(Menu, 'make_primary', side_effect=IntegrityError):
            with self.assertRaises(services.ConflictError):
                services.update_menu(menu.pk, {'make_primary': True}, self.user)

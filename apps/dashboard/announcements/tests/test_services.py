import datetime
import json

from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.dashboard.ajax import InvalidData
from apps.dashboard.announcements import services
from apps.dashboard.announcements.models import AnnouncementBar, AnnouncementMessage
from apps.dashboard.announcements.tests.utils import (TenantTestCase, make_bar, make_category, make_message,
                                                      make_product, make_user, message_payload)

NOW = datetime.datetime(2030, 6, 1, 12, 0)
DAY = datetime.timedelta(days=1)


class SaveTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        self.staff = make_user('acme-test-staff', staff=True)

    def save(self, user=None, **data):
        return services.save_bar(data, user or self.staff)

    def texts(self):
        return list(AnnouncementMessage.objects.order_by('position').values_list('text', flat=True))

    def test_creates_the_bar_with_messages(self):
        bar = self.save(version=None, style='brand', messages=[message_payload('ACME-TEST one'),
                                                               message_payload('ACME-TEST two')])
        self.assertEqual(bar.style, 'brand')
        self.assertEqual(self.texts(), ['ACME-TEST one', 'ACME-TEST two'])

    def test_create_when_a_bar_exists_is_a_conflict(self):
        make_bar()
        with self.assertRaises(services.StaleBarError):
            self.save(version=None, messages=[])

    def test_stale_version_is_refused_and_nothing_changes(self):
        bar = make_bar()
        make_message(bar, 'ACME-TEST kept')
        with self.assertRaises(services.StaleBarError):
            self.save(version='2000-01-01T00:00:00', messages=[])
        self.assertEqual(self.texts(), ['ACME-TEST kept'])

    def test_update_reorder_add_and_delete(self):
        bar = make_bar()
        first = make_message(bar, 'ACME-TEST first')
        second = make_message(bar, 'ACME-TEST second')
        make_message(bar, 'ACME-TEST removed')
        self.save(version=bar.version, interval_seconds=8, messages=[
            message_payload('ACME-TEST second, edited', id=second.pk),
            message_payload('ACME-TEST new'),
            message_payload(first.text, id=first.pk),
        ])
        self.assertEqual(self.texts(), ['ACME-TEST second, edited', 'ACME-TEST new', 'ACME-TEST first'])
        self.assertEqual(AnnouncementBar.current().interval_seconds, 8)
        self.assertEqual(AnnouncementMessage.objects.get(text='ACME-TEST first').pk, first.pk)

    def test_saving_clears_needs_review(self):
        bar = make_bar(needs_review=True)
        self.save(version=bar.version, messages=[])
        self.assertFalse(AnnouncementBar.current().needs_review)

    def test_non_staff_is_refused(self):
        for user in (make_user('acme-test-customer'), None):
            with self.subTest(user=user), self.assertRaises(PermissionDenied):
                services.save_bar({'version': None, 'messages': []}, user)
        self.assertIsNone(AnnouncementBar.current())

    def test_at_most_ten_messages(self):
        with self.assertRaises(InvalidData) as error:
            self.save(version=None, messages=[message_payload() for _ in range(11)])
        self.assertIn('messages', error.exception.errors)

    def test_field_errors_name_the_message(self):
        with self.assertRaises(InvalidData) as error:
            self.save(version=None, interval_seconds=99, messages=[
                message_payload('ACME-TEST fine'),
                message_payload(''),
                message_payload('ACME-TEST bad url', link_type='url', link_url='javascript:alert(1)'),
                message_payload('ACME-TEST two\nlines'),
                message_payload('ACME-TEST no target', link_type='category'),
            ])
        errors = error.exception.errors
        self.assertEqual(sorted(errors), ['interval_seconds', 'messages.1.text', 'messages.2.link_url',
                                          'messages.3.text', 'messages.4.link_category'])
        self.assertIsNone(AnnouncementBar.current())

    def test_types_are_checked(self):
        cases = [{'autoplay': 'yes'}, {'interval_seconds': True}, {'interval_seconds': '5'}, {'messages': {}},
                 {'messages': [message_payload(text=5)]}, {'messages': [message_payload(id='1')]},
                 {'messages': [message_payload(is_visible='false')]}]
        for data in cases:
            with self.subTest(data=data), self.assertRaises(InvalidData):
                self.save(version=None, **data)

    def test_ids_from_elsewhere_are_refused(self):
        bar = make_bar()
        message = make_message(bar)
        with self.assertRaises(InvalidData) as error:
            self.save(version=bar.version, messages=[message_payload(id=message.pk + 1000)])
        self.assertIn('messages.0.id', error.exception.errors)
        with self.assertRaises(InvalidData):
            self.save(version=bar.version, messages=[message_payload(id=message.pk), message_payload(id=message.pk)])

    def test_audit_names_fields_but_never_text(self):
        bar = make_bar()
        with self.assertLogs('primzel.audit', 'INFO') as logs:
            self.save(version=bar.version, style='light',
                      messages=[message_payload('ACME-TEST secret text', link_type='url', link_url='/acme-secret/')])
        line = logs.output[0]
        self.assertIn('action=updated', line)
        self.assertIn('fields=messages,style', line)
        self.assertIn('schema={}'.format(connection.schema_name), line)
        self.assertNotIn('secret', line)

    def test_save_clears_the_storefront_cache(self):
        bar = make_bar()
        make_message(bar, 'ACME-TEST old')
        self.assertEqual(services.storefront_bar(NOW)['messages'][0]['text'], 'ACME-TEST old')
        with self.captureOnCommitCallbacks(execute=True):
            self.save(version=bar.version, messages=[message_payload('ACME-TEST new')])
        self.assertEqual(services.storefront_bar(NOW)['messages'][0]['text'], 'ACME-TEST new')


class WorkerCacheTests(TenantTestCase):
    def test_a_save_in_another_worker_is_seen_without_a_cache_delete(self):
        bar = make_bar()
        make_message(bar, 'ACME-TEST old')
        self.assertEqual(services.storefront_bar(NOW)['messages'][0]['text'], 'ACME-TEST old')
        # Another gunicorn worker saves: its LocMemCache delete never reaches this process's cache.
        AnnouncementMessage.objects.update(text='ACME-TEST new')
        AnnouncementBar.objects.update(style='brand', updated_at=bar.updated_at + datetime.timedelta(seconds=1))
        result = services.storefront_bar(NOW)
        self.assertEqual(result['messages'][0]['text'], 'ACME-TEST new')
        self.assertEqual(result['style_class'], services.STYLE_CLASSES['brand'])

    def test_cached_copy_costs_one_query(self):
        make_message(make_bar())
        services.storefront_bar(NOW)
        with CaptureQueriesContext(connection) as queries:
            services.storefront_bar(NOW)
        # django-tenants also sets the search path; only the version is read from the store's tables.
        self.assertEqual(len([q for q in queries if 'announcements_' in q['sql']]), 1)


class StorefrontTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        self.bar = make_bar()

    def texts(self, at=NOW):
        return [m['text'] for m in services.storefront_bar(at)['messages']]

    def test_only_live_messages_in_order(self):
        make_message(self.bar, 'ACME-TEST live')
        make_message(self.bar, 'ACME-TEST hidden', is_visible=False)
        make_message(self.bar, 'ACME-TEST scheduled', starts_at=NOW + DAY)
        make_message(self.bar, 'ACME-TEST ended', ends_at=NOW - DAY)
        make_message(self.bar, 'ACME-TEST window', starts_at=NOW - DAY, ends_at=NOW + DAY)
        self.assertEqual(self.texts(), ['ACME-TEST live', 'ACME-TEST window'])
        # Schedules are checked on the cached copy, so they start and end without a write.
        self.assertEqual(self.texts(NOW + 2 * DAY), ['ACME-TEST live', 'ACME-TEST scheduled'])

    def test_show_messages_off(self):
        make_message(self.bar)
        AnnouncementBar.objects.update(show_messages=False)
        self.assertEqual(self.texts(), [])

    def test_no_bar_shows_nothing(self):
        self.bar.delete()
        result = services.storefront_bar(NOW)
        self.assertEqual(result['messages'], [])
        self.assertEqual(result['style_class'], 'topbar-dark bg-dark')

    def test_carousel_options(self):
        make_message(self.bar, 'ACME-TEST one')
        self.assertFalse(services.storefront_bar(NOW)['rotating'])
        cache.clear()
        make_message(self.bar, 'ACME-TEST two')
        AnnouncementBar.objects.update(interval_seconds=7)
        result = services.storefront_bar(NOW)
        self.assertTrue(result['rotating'])
        self.assertEqual(json.loads(result['carousel_options']),
                         {'autoplay': True, 'autoplayTimeout': 7000, 'controls': True, 'mode': 'gallery',
                          'nav': False})
        cache.clear()
        AnnouncementBar.objects.update(autoplay=False)
        self.assertFalse(json.loads(services.storefront_bar(NOW)['carousel_options'])['autoplay'])

    def test_links(self):
        make_message(self.bar, 'ACME-TEST category', link_type='category', link_category=make_category())
        make_message(self.bar, 'ACME-TEST external', link_type='url', link_url='https://example.test/')
        make_message(self.bar, 'ACME-TEST private', link_type='product', link_product=make_product(is_public=False))
        category, external, private = services.storefront_bar(NOW)['messages']
        self.assertTrue(category['url'].startswith('/'))
        self.assertFalse(category['external'])
        self.assertEqual(external['url'], 'https://example.test/')
        self.assertTrue(external['external'])
        self.assertIsNone(private['url'])

    def test_style_classes(self):
        for style, css in services.STYLE_CLASSES.items():
            cache.clear()
            AnnouncementBar.objects.update(style=style)
            with self.subTest(style=style):
                self.assertEqual(services.storefront_bar(NOW)['style_class'], css)

    def test_cache_key_is_per_schema(self):
        self.assertIn(connection.schema_name, services.cache_key())


class SerializeTests(TenantTestCase):
    def test_no_bar(self):
        data = services.serialize(None, NOW)
        self.assertIsNone(data['version'])
        self.assertEqual(data['messages'], [])
        self.assertEqual(data['limits']['max_messages'], 10)

    def test_messages_and_broken_links(self):
        bar = make_bar(needs_review=True)
        make_message(bar, 'ACME-TEST private', link_type='product', link_product=make_product(is_public=False))
        data = services.serialize(bar, NOW)
        self.assertTrue(data['needs_review'])
        message = data['messages'][0]
        self.assertEqual((message['status'], message['link_type'], message['broken']), ('live', 'product', True))
        self.assertEqual(message['target_label'], 'ACME-TEST Product')

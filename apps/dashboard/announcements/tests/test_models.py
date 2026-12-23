import datetime

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from apps.dashboard.announcements.models import AnnouncementBar, AnnouncementMessage
from apps.dashboard.announcements.tests.utils import TenantTestCase, make_bar, make_message

NOW = datetime.datetime(2030, 6, 1, 12, 0)
HOUR = datetime.timedelta(hours=1)


class BarTests(TenantTestCase):
    def test_current_is_none_until_saved(self):
        self.assertIsNone(AnnouncementBar.current())
        bar = make_bar()
        self.assertEqual(AnnouncementBar.current(), bar)

    def test_only_one_row(self):
        make_bar()
        with self.assertRaises(IntegrityError), transaction.atomic():
            AnnouncementBar.objects.create(pk=2)

    def test_defaults(self):
        bar = make_bar()
        self.assertEqual((bar.show_messages, bar.autoplay, bar.interval_seconds, bar.style),
                         (True, True, 5, AnnouncementBar.STYLE_DARK))

    def test_interval_bounds(self):
        bar = make_bar()
        for value in (2, 16):
            bar.interval_seconds = value
            with self.subTest(value=value), self.assertRaises(ValidationError):
                bar.full_clean()


class MessageTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        self.bar = make_bar()

    def test_status(self):
        cases = [
            ({}, 'live'),
            ({'is_visible': False}, 'hidden'),
            ({'starts_at': NOW + HOUR}, 'scheduled'),
            ({'ends_at': NOW}, 'ended'),
            ({'starts_at': NOW - HOUR, 'ends_at': NOW + HOUR}, 'live'),
        ]
        for fields, status in cases:
            with self.subTest(fields=fields):
                message = AnnouncementMessage(bar=self.bar, text='ACME-TEST', **fields)
                self.assertEqual(message.status(NOW), status)
                self.assertEqual(message.is_live(NOW), status == 'live')

    def test_end_must_follow_start(self):
        message = AnnouncementMessage(bar=self.bar, text='ACME-TEST', starts_at=NOW, ends_at=NOW)
        with self.assertRaises(ValidationError) as error:
            message.full_clean()
        self.assertIn('ends_at', error.exception.message_dict)

    def test_link_is_optional_but_validated(self):
        AnnouncementMessage(bar=self.bar, text='ACME-TEST').full_clean()
        message = AnnouncementMessage(bar=self.bar, text='ACME-TEST', link_type='url', link_url='javascript:alert(1)')
        with self.assertRaises(ValidationError):
            message.full_clean()

    def test_text_is_at_most_120_characters(self):
        with self.assertRaises(ValidationError):
            AnnouncementMessage(bar=self.bar, text='x' * 121).full_clean()

    def test_ordering_and_cascade(self):
        second = make_message(self.bar, 'ACME-TEST 2', position=1)
        first = make_message(self.bar, 'ACME-TEST 1', position=0)
        self.assertEqual(list(self.bar.messages.all()), [first, second])
        self.bar.delete()
        self.assertFalse(AnnouncementMessage.objects.exists())

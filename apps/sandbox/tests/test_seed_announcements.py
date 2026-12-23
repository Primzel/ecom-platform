"""The announcement bar seeder. Every value is obviously fake (ACME-TEST, example.test)."""
from django.utils import timezone

from apps.dashboard.announcements import services
from apps.dashboard.announcements.models import BAR_PK, AnnouncementBar, AnnouncementMessage
from apps.sandbox import scenarios
from apps.sandbox.seeders import resolve
from apps.sandbox.tests.test_seed_command import SandboxTestCase, seed

THEME_MESSAGES = ['Free shipping for order over 10000', 'We return money within 7 days',
                  'Friendly 24/7 customer support']


def texts():
    return list(AnnouncementMessage.objects.order_by('position', 'pk').values_list('text', flat=True))


def live_texts():
    return [m['text'] for m in services.storefront_bar(timezone.now())['messages']]


class AnnouncementSeedTests(SandboxTestCase):
    def setUp(self):
        super().setUp()
        self.addCleanup(lambda: services.cache.delete(services.cache_key()))

    def test_dependencies(self):
        self.assertEqual([s.name for s in resolve(['announcements'])], ['catalogue', 'announcements'])

    def test_seeds_before_the_store_messages_and_shows_only_live_ones(self):
        self.assertEqual(texts(), THEME_MESSAGES)  # from the data migration
        with self.captureOnCommitCallbacks(execute=True):
            output = seed('--only', 'announcements')
        seeded = [spec['text'] for spec in scenarios.ANNOUNCEMENTS]
        self.assertEqual(texts(), seeded + THEME_MESSAGES)
        self.assertIn('ACME-TEST free delivery on eggs', output)
        expected_live = [spec['text'] for spec in scenarios.ANNOUNCEMENTS if spec['expect_live']] + THEME_MESSAGES
        self.assertEqual(live_texts(), expected_live)
        bar = AnnouncementBar.current()
        self.assertEqual((bar.show_messages, bar.autoplay, bar.interval_seconds, bar.style),
                         (True, True, 5, 'dark'))
        category = AnnouncementMessage.objects.get(text='ACME-TEST free delivery on eggs')
        self.assertEqual(category.link_category.name, 'Eggs')

    def test_second_run_changes_nothing(self):
        seed('--only', 'announcements')
        first = list(AnnouncementMessage.objects.order_by('position').values_list('pk', 'text', 'position'))
        seed('--only', 'announcements')
        self.assertEqual(list(AnnouncementMessage.objects.order_by('position').values_list('pk', 'text', 'position')),
                         first)

    def test_store_messages_are_never_removed_to_make_room(self):
        bar = AnnouncementBar.objects.get(pk=BAR_PK)
        for number in range(5):
            AnnouncementMessage.objects.create(bar=bar, text='Store message {}'.format(number), position=3 + number)
        output = seed('--only', 'announcements')
        self.assertEqual(AnnouncementMessage.objects.count(), 10)
        self.assertEqual(AnnouncementMessage.objects.exclude(text__startswith='ACME-TEST').count(), 8)
        self.assertIn('bar is full', output)

    def test_minimal_profile(self):
        seed('--profile', 'minimal', '--only', 'announcements')
        self.assertEqual(texts(), ['ACME-TEST free delivery on eggs'] + THEME_MESSAGES)

    def test_reset_deletes_only_seeded_messages(self):
        seed('--only', 'announcements')
        output = seed('--only', 'announcements', '--reset', '--yes')
        self.assertIn('announcement messages', output)
        from apps.sandbox.seeders.announcements import AnnouncementsSeeder
        from apps.sandbox.seeders.base import Context
        AnnouncementsSeeder().reset(Context())
        self.assertEqual(texts(), THEME_MESSAGES)

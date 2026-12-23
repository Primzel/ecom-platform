"""Factories for announcement bar tests. All data is obviously fake (ACME-TEST)."""
from django.core.cache import cache

from apps.dashboard.announcements import services
from apps.dashboard.announcements.models import BAR_PK, AnnouncementBar, AnnouncementMessage
from apps.dashboard.banners.tests.utils import TenantTestCase as BaseTenantTestCase  # local storages, no S3
from apps.dashboard.configurable_menu.tests.utils import make_category, make_page, make_product, make_user  # noqa: F401


class TenantTestCase(BaseTenantTestCase):
    """Starts every test with no bar (the data migration creates one in the test schema) and an empty cache."""

    def setUp(self):
        super().setUp()
        AnnouncementBar.objects.all().delete()
        cache.delete(services.cache_key())
        self.addCleanup(cache.delete, services.cache_key())


def make_bar(**fields):
    return AnnouncementBar.objects.create(pk=BAR_PK, **fields)


def make_message(bar, text='ACME-TEST message', **fields):
    fields.setdefault('position', bar.messages.count())
    return AnnouncementMessage.objects.create(bar=bar, text=text, **fields)


def message_payload(text='ACME-TEST message', **fields):
    payload = {'id': None, 'text': text, 'link_type': '', 'link_url': '', 'link_category': None,
               'link_product': None, 'link_page': None, 'is_visible': True, 'starts_at': None, 'ends_at': None}
    payload.update(fields)
    return payload

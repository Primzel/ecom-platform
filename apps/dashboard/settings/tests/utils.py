"""Factories for store settings tests. All data is obviously fake (ACME-TEST, example.test)."""
from apps.dashboard.banners.tests.utils import TenantTestCase, image_file, make_user  # noqa: F401
from apps.dashboard.settings.models import Setting


def make_setting(store_name='ACME-TEST Store', is_active=True, logo=False, **fields):
    setting = Setting(store_name=store_name, is_active=is_active, **fields)
    if logo:
        setting.logo = image_file()
    setting.save()
    return setting

"""Seeders in dependency order. ``resolve`` picks a subset and pulls in what it depends on."""
from django.core.management import CommandError

from apps.sandbox.seeders.announcements import AnnouncementsSeeder
from apps.sandbox.seeders.banners import BannersSeeder
from apps.sandbox.seeders.catalogue import CatalogueSeeder
from apps.sandbox.seeders.customers import CustomersSeeder
from apps.sandbox.seeders.footer import FooterSeeder
from apps.sandbox.seeders.menus import MenusSeeder
from apps.sandbox.seeders.payments import PaymentsSeeder
from apps.sandbox.seeders.plan import PlanSeeder
from apps.sandbox.seeders.shipping import ShippingSeeder
from apps.sandbox.seeders.site import SiteSeeder
from apps.sandbox.seeders.stock import StockSeeder

SEEDERS = [SiteSeeder(), PlanSeeder(), CatalogueSeeder(), StockSeeder(), PaymentsSeeder(), ShippingSeeder(), CustomersSeeder(),
           MenusSeeder(), FooterSeeder(), BannersSeeder(), AnnouncementsSeeder()]
BY_NAME = {seeder.name: seeder for seeder in SEEDERS}


def resolve(only=None):
    """Seeders to run, in order. ``only`` is a list of names; their dependencies are added."""
    if not only:
        return list(SEEDERS)
    unknown = sorted(set(only) - set(BY_NAME))
    if unknown:
        raise CommandError('Unknown seeder(s): {}. Choose from: {}.'.format(', '.join(unknown), ', '.join(BY_NAME)))
    wanted = set()

    def add(name):
        if name not in wanted:
            wanted.add(name)
            for dependency in BY_NAME[name].depends_on:
                add(dependency)

    for name in only:
        add(name)
    return [seeder for seeder in SEEDERS if seeder.name in wanted]

"""Shipping methods (OrderAndItemCharges, which the store's shipping repository offers)."""
import io

from django.core.management import call_command
from oscar.core.loading import get_model

from apps.sandbox import scenarios
from apps.sandbox.seeders.base import Seeder

Country = get_model('address', 'Country')
OrderAndItemCharges = get_model('shipping', 'OrderAndItemCharges')


def ensure_countries():
    if not Country.objects.exists():
        call_command('oscar_populate_countries', '--initial-only', verbosity=0, stdout=io.StringIO())


class ShippingSeeder(Seeder):
    name = 'shipping'

    def seed(self, ctx):
        ensure_countries()
        Country.objects.filter(iso_3166_1_a2=ctx.domestic_country).update(is_shipping_country=True)
        for scenario in scenarios.SHIPPING_METHODS:
            if not ctx.wants(scenario):
                continue
            method, _ = OrderAndItemCharges.objects.update_or_create(code=scenario['code'], defaults={
                'name': scenario['name'], 'description': 'ACME-TEST: {}'.format(scenario['purpose']),
                'price_per_order': scenario['per_order'], 'price_per_item': scenario['per_item'],
                'free_shipping_threshold': scenario.get('threshold')})
            codes = scenario.get('countries')
            if codes == 'domestic':
                codes = [ctx.domestic_country]
            if codes:
                Country.objects.filter(iso_3166_1_a2__in=codes).update(is_shipping_country=True)
                method.countries.set(Country.objects.filter(iso_3166_1_a2__in=codes))
            else:
                method.countries.clear()
            ctx.manifest.add('shipping', scenario['code'], scenario['purpose'])

    def reset(self, ctx):
        methods = OrderAndItemCharges.objects.filter(code__startswith='acme-test')
        count = methods.count()
        methods.delete()
        return {'shipping methods': count}

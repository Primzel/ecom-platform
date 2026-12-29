"""Stock records in every availability and price state, from the scenario tables."""
from oscar.core.loading import get_model

from apps.dashboard.settings.currency import store_currency
from apps.sandbox import scenarios
from apps.sandbox.seeders.base import Seeder
from apps.sandbox.seeders.catalogue import child_upc

Partner = get_model('partner', 'Partner')
Product = get_model('catalogue', 'Product')
StockRecord = get_model('partner', 'StockRecord')


def stock_rows(ctx):
    """(product upc, stock spec) for every seeded product, standalone and child."""
    for scenario in scenarios.STANDALONE:
        if ctx.wants(scenario):
            for spec in scenario['stock']:
                yield scenario['upc'], spec
    for scenario in scenarios.PARENTS:
        if ctx.wants(scenario):
            for color, size, price, num_in_stock, _public in scenario['variants']:
                yield child_upc(scenario['upc'], color, size), scenarios.stock(price, num_in_stock=num_in_stock)


class StockSeeder(Seeder):
    name = 'stock'
    depends_on = ('catalogue',)

    def seed(self, ctx):
        currency = store_currency()
        partners = {name: Partner.objects.get_or_create(name=name)[0] for name in scenarios.PARTNERS}
        products = {p.upc: p for p in Product.objects.filter(upc__startswith='ACME-TEST')}
        count = 0
        for upc, spec in stock_rows(ctx):
            product = products.get(upc)
            if product is None:
                continue
            partner = partners[spec['partner']]
            StockRecord.objects.update_or_create(product=product, partner=partner, defaults={
                'partner_sku': '{}@{}'.format(upc, 'B' if partner.name == scenarios.PARTNER_B else 'A'),
                'price_currency': currency, 'price': spec['price'], 'num_in_stock': spec['num_in_stock'],
                'num_allocated': spec['num_allocated'], 'low_stock_threshold': spec['low_stock_threshold']})
            count += 1
        ctx.manifest.add('stock', '{} records'.format(count), 'Currency {}'.format(currency))

    def reset(self, ctx):
        records = StockRecord.objects.filter(partner__name__in=scenarios.PARTNERS)
        count = records.count()
        records.delete()
        return {'stock records': count}

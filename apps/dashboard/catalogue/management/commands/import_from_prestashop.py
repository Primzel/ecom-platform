import os
from urllib.parse import urlparse

from django.core.management import BaseCommand, CommandError
from django.db import connection
from django_tenants.utils import get_public_schema_name

from apps.dashboard.settings.currency import store_currency
from apps.subscriptions.guards import FeatureDisabled, require_feature
from utils.prestashop.admin_api import AdminApiClient
from utils.prestashop.client import PrestaShopClient, PrestaShopError
from utils.prestashop.importer import PrestaShopImporter
from utils.prestashop.sources import AdminApiSource, WebserviceSource


class Command(BaseCommand):
    help = ('Import catalogue products (categories, price, stock, images) from a PrestaShop shop. Run per tenant: '
            'manage.py tenant_command import_from_prestashop --schema=<schema> <host>. '
            'Credentials come from the environment: PRESTASHOP_CLIENT_ID + PRESTASHOP_CLIENT_SECRET for the '
            'PrestaShop 9 Admin API (needs scopes product_read, category_read), or PRESTASHOP_WS_KEY for the '
            'legacy Webservice.')

    def add_arguments(self, parser):
        parser.add_argument('host', help='PrestaShop shop URL, e.g. https://shop.example.com')
        parser.add_argument('--api', choices=['auto', 'admin', 'webservice'], default='auto',
                            help='Which API to read from. auto: Admin API when PRESTASHOP_CLIENT_ID and '
                                 'PRESTASHOP_CLIENT_SECRET are set, otherwise the Webservice.')
        parser.add_argument('--ws-key', default=None,
                            help='Webservice key (Webservice API only). Prefer the PRESTASHOP_WS_KEY variable.')
        parser.add_argument('--locale', default=None,
                            help='Admin API language, e.g. en-US (default: the first language returned)')
        parser.add_argument('--language', type=int, default=1, help='Webservice language id (default: 1)')
        parser.add_argument('--partner', default='PrestaShop', help='Oscar partner for stock records')
        parser.add_argument('--product-class', default='Default', help='Oscar product class for new products')
        parser.add_argument('--currency', default=None, help="Price currency (default: the store's currency)")
        parser.add_argument('--skip-images', action='store_true', help='Do not download product images')
        parser.add_argument('--limit', type=int, default=None, help='Import at most this many products')
        parser.add_argument('--dry-run', action='store_true', help='Fetch and map products without writing')

    def _source(self, host, options):
        client_id = os.environ.get('PRESTASHOP_CLIENT_ID')
        client_secret = os.environ.get('PRESTASHOP_CLIENT_SECRET')
        ws_key = options['ws_key'] or os.environ.get('PRESTASHOP_WS_KEY')

        api = options['api']
        if api == 'auto':
            api = 'admin' if client_id and client_secret else 'webservice'

        if api == 'admin':
            if not (client_id and client_secret):
                raise CommandError('Admin API needs PRESTASHOP_CLIENT_ID and PRESTASHOP_CLIENT_SECRET.')
            return 'Admin API', AdminApiSource(AdminApiClient(host, client_id, client_secret), locale=options['locale'])

        if not ws_key:
            raise CommandError('Missing credentials: set PRESTASHOP_CLIENT_ID and PRESTASHOP_CLIENT_SECRET '
                               '(Admin API) or PRESTASHOP_WS_KEY (Webservice).')
        return 'Webservice', WebserviceSource(PrestaShopClient(host, ws_key), language_id=options['language'])

    def handle(self, *args, **options):
        if connection.schema_name == get_public_schema_name():
            raise CommandError('Refusing to import into the public schema. Run it for one tenant: '
                               'manage.py tenant_command import_from_prestashop --schema=<schema> <host>')

        try:
            require_feature(connection.tenant, 'catalogue.import_prestashop')
        except FeatureDisabled:
            raise CommandError('PrestaShop import is not included in this store\'s plan.')

        host = options['host']
        if urlparse(host).scheme not in ('http', 'https') or not urlparse(host).netloc:
            raise CommandError('host must be an http(s) URL, e.g. https://shop.example.com')

        api_name, source = self._source(host, options)
        importer = PrestaShopImporter(
            source,
            partner_name=options['partner'],
            product_class_name=options['product_class'],
            currency=options['currency'] or store_currency(),
            import_images=not options['skip_images'],
            limit=options['limit'],
            dry_run=options['dry_run'],
        )
        try:
            stats = importer.run()
        except PrestaShopError as error:
            raise CommandError(str(error))

        prefix = '[dry run] would have ' if options['dry_run'] else ''
        self.stdout.write(self.style.SUCCESS(
            '{}created {created}, updated {updated}, failed {failed} products into schema "{schema}" via the {api}; '
            'images {images} (errors {image_errors}); '
            'skipped at plan limit: {skipped_limit} products, {skipped_category_limit} categories'.format(
                prefix, schema=connection.schema_name, api=api_name, **stats)))

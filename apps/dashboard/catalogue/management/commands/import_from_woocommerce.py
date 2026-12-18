from django.core.management import BaseCommand, CommandError
from django.db import connection
from django_tenants.utils import get_public_schema_name

from apps.subscriptions.guards import FeatureDisabled
from celery_tasks.wordpress_import_tasks import import_categories_from_wordpress


class Command(BaseCommand):
    def add_arguments(self, parser):
        parser.add_argument('host', type=str, help='wordpress instance server url')
        parser.add_argument('consumer_key', type=str, help='woocommerce consumer key')
        parser.add_argument('consumer_secret', type=str, help='woocommerce consumer secret')

    def handle(self, *args, **options):
        if connection.schema_name == get_public_schema_name():
            raise CommandError('Refusing to import into the public schema. Run it for one tenant: '
                               'manage.py tenant_command import_from_woocommerce --schema=<schema> '
                               '<host> <consumer_key> <consumer_secret>')
        try:
            stats = import_categories_from_wordpress(**options)
        except FeatureDisabled:
            raise CommandError('WooCommerce import is not included in this store\'s plan.')

        self.stdout.write(self.style.SUCCESS(
            'WooCommerce import finished into schema "{schema}"; '
            'skipped at plan limit: {skipped_limit} products, {skipped_category_limit} categories, '
            '{skipped_category_links} category links'.format(schema=connection.schema_name, **stats)))

"""Create the missing django.contrib.sites rows for store domains (#70). Idempotent; never changes or deletes rows."""
from django.core.management import BaseCommand
from django.db import transaction

from multitenancy.sites import domains_without_site, ensure_site


class Command(BaseCommand):
    help = 'Create a Site row for every store domain that has none, so those stores can place orders.'

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true', help='List the domains; create nothing.')

    def handle(self, *args, **options):
        missing = list(domains_without_site().values_list('domain', flat=True))
        for domain in missing:
            self.stdout.write('{} {}'.format('would create' if options['dry_run'] else 'create', domain))
        if options['dry_run']:
            self.stdout.write('{} missing, nothing created (dry run).'.format(len(missing)))
            return
        with transaction.atomic():
            created = sum(ensure_site(domain)[1] for domain in missing)
        self.stdout.write(self.style.SUCCESS('{} created.'.format(created)))

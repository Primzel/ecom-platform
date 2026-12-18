from django.core.management import BaseCommand

from apps.subscriptions.sync import sync_entitlements


class Command(BaseCommand):
    help = 'Copy the entitlement registry into the database (runs automatically after migrate).'

    def handle(self, *args, **options):
        self.stdout.write(self.style.SUCCESS('Entitlements synced: {}'.format(sync_entitlements())))

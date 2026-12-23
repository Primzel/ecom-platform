"""
Fill one store with labelled ACME-TEST data for every product, stock, payment, shipping, menu, banner and
announcement bar scenario.

    manage.py tenant_command seed_sandbox --schema=<schema> [--profile minimal] [--only payments,shipping]

Idempotent: running it again restores the scenario state. ``--reset --yes`` deletes only seeded rows first.
Refuses to run outside DEBUG / SANDBOX_SEED_ALLOWED, on the public schema, or against an unlisted database host.
"""
from django.core.management import BaseCommand, CommandError
from django.db import connection, transaction

from apps.sandbox import guards, scenarios
from apps.sandbox.seeders import SEEDERS, resolve
from apps.sandbox.seeders.base import FULL, PROFILES, Context

SCENARIO_TABLES = {
    'catalogue': lambda: scenarios.STANDALONE + scenarios.PARENTS,
    'payments': lambda: scenarios.PAYMENT_METHODS,
    'shipping': lambda: scenarios.SHIPPING_METHODS,
    'customers': lambda: scenarios.CUSTOMERS + [scenarios.STAFF],
    'menus': lambda: scenarios.MENUS,
    'banners': lambda: scenarios.BANNERS,
    'announcements': lambda: scenarios.ANNOUNCEMENTS,
}


def ask(prompt):
    """Interactive yes/no. No terminal (e.g. docker exec without -t) counts as no."""
    try:
        return input(prompt).strip().lower() in ('y', 'yes')
    except EOFError:
        return False


class Command(BaseCommand):
    help = 'Seed this store with ACME-TEST sandbox data. Dev and sandbox only.'

    def add_arguments(self, parser):
        parser.add_argument('--profile', choices=PROFILES, default=FULL,
                            help='minimal: one item per case, for smoke runs. full (default): every variation.')
        parser.add_argument('--only', default='',
                            help='Comma-separated seeders: {}. Dependencies are added.'.format(
                                ','.join(s.name for s in SEEDERS)))
        parser.add_argument('--domestic-country', default='GB', help='ISO code for domestic shipping/addresses.')
        parser.add_argument('--reset', action='store_true', help='Delete seeded rows (ACME-TEST only) first.')
        parser.add_argument('--yes', action='store_true', help='Confirm --reset without a prompt.')
        parser.add_argument('--dry-run', action='store_true', help='Show what would be seeded; write nothing.')
        parser.add_argument('--allow-unlisted-db-host', action='store_true',
                            help='Allow a database host outside SANDBOX_SEED_DB_HOSTS. Needs SANDBOX_SEED_ALLOWED.')

    def handle(self, *args, **options):
        guards.check_all(connection.schema_name, override_db_host=options['allow_unlisted_db_host'])
        only = [name.strip() for name in options['only'].split(',') if name.strip()]
        seeders = resolve(only)
        ctx = Context(profile=options['profile'], domestic_country=options['domestic_country'].upper())

        for seeder in seeders:
            seeder.preflight(ctx)
        if options['dry_run']:
            return self.dry_run(seeders, ctx)
        if options['reset']:
            self.reset(seeders, ctx, confirmed=options['yes'])

        for seeder in seeders:
            with transaction.atomic():
                seeder.seed(ctx)
            self.stdout.write('seeded {}'.format(seeder.name))

        self.stdout.write('')
        self.stdout.write(ctx.manifest.render())
        if ctx.passwords:
            # Shown once, on this terminal only. Never logged.
            self.stdout.write('')
            self.stdout.write(self.style.WARNING('Generated passwords for new users (shown once):'))
            for email, password in ctx.passwords.items():
                self.stdout.write('  {}  {}'.format(email, password))
        self.stdout.write(self.style.SUCCESS('Sandbox data seeded into schema "{}" (profile {}).'.format(
            connection.schema_name, ctx.profile)))

    def dry_run(self, seeders, ctx):
        self.stdout.write('Dry run for schema "{}" (profile {}). Nothing is written.'.format(
            connection.schema_name, ctx.profile))
        for seeder in seeders:
            table = SCENARIO_TABLES.get(seeder.name)
            count = '' if table is None else ' ({} scenarios)'.format(sum(1 for s in table() if ctx.wants(s)))
            self.stdout.write('  would seed {}{}'.format(seeder.name, count))

    def reset(self, seeders, ctx, confirmed):
        """Delete seeded rows in reverse dependency order, in one transaction, after showing the counts."""
        with transaction.atomic():
            counts = {}
            for seeder in reversed(seeders):
                for label, count in seeder.reset(ctx).items():
                    counts[label] = counts.get(label, 0) + count
            summary = ', '.join('{} {}'.format(count, label) for label, count in counts.items()) or 'nothing'
            self.stdout.write('Reset removes seeded rows only: {}.'.format(summary))
            if not confirmed and not ask('Delete these rows? [y/N] '):
                transaction.set_rollback(True)
                raise CommandError('Reset cancelled. Nothing was deleted.')

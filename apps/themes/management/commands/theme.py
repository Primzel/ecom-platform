"""manage.py theme <subcommand>: build, sign, publish, install and serve storefront themes.

    keygen  --key-id ID --tier platform|partner|store --out PATH   make a signing key (private key written 0600)
    build   SRC [--out FILE] [--version V]                    package a theme folder (validates it)
    publish SRC --key PATH --key-id ID [--version V]          build, sign and publish to THEME_STORE
    install NAME VERSION                                      verify and register a published version
    approve NAME VERSION                                      let stores choose it
    warm                                                      fill this instance's cache with pinned versions
    migrate-legacy                                            pin stores still on Tenant.template_dir_name
    dev     NAME [--schema S]                                 watch themes/NAME: save, reload the page
    takedown --version ID --reason TEXT                       pull a live store theme version now (IR-4 kill switch)
    purge_store --schema S [--dry-run] [--yes]                offboarding: remove a store's own themes, versions,
                [--force-feature-on]                          upload jobs, packages, assets and quarantined uploads
                                                              (refused while the store's custom-themes feature is on)

Commands act as the system (audit user_id=None): only operators with shell access can run them.
"""
import itertools
import json
import os
import re
import time
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django_tenants.utils import get_public_schema_name, schema_context

from apps.themes import services
from apps.themes.cache import get_cache
from apps.themes.errors import NotAllowed, ThemeError
from apps.themes.manifest import check_name_version
from apps.themes.models import ThemeVersion
from apps.themes.package import build_package, digest
from apps.themes.signing import DEV_KEY_IDS, ensure_dev_key, generate_keypair, sign
from apps.themes.store import get_store

DEV_POLL_SECONDS = 0.5
# The same shape the deployment accepts for THEME_STORE_SIGNING_KEY_ID (cloudformation/task-definitions.yml).
KEY_ID_RE = re.compile(r'^[A-Za-z0-9._-]{1,64}$')


class Command(BaseCommand):
    help = 'Build, sign, publish, install and serve storefront themes.'

    def add_arguments(self, parser):
        sub = parser.add_subparsers(dest='subcommand', required=True)

        keygen = sub.add_parser('keygen', help='Create an Ed25519 signing key pair.')
        keygen.add_argument('--key-id', required=True)
        # store: the platform's one key for signing store uploads server-side (apps.themes.store_signing).
        keygen.add_argument('--tier', required=True, choices=('platform', 'partner', 'store'))
        keygen.add_argument('--out', required=True, help='Where to write the private key (must not exist).')

        build = sub.add_parser('build', help='Package and validate a theme folder.')
        build.add_argument('source')
        build.add_argument('--out')
        build.add_argument('--version')

        publish = sub.add_parser('publish', help='Build, sign and publish a theme to THEME_STORE.')
        publish.add_argument('source')
        publish.add_argument('--key', required=True, help='Private key file (PEM).')
        publish.add_argument('--key-id', required=True)
        publish.add_argument('--version')

        for name in ('install', 'approve'):
            command = sub.add_parser(name)
            command.add_argument('name')
            command.add_argument('version')

        sub.add_parser('warm', help="Fill this instance's cache with every pinned version.")
        sub.add_parser('migrate-legacy', help='Pin stores that still rely on Tenant.template_dir_name.')

        takedown = sub.add_parser('takedown', help='Pull a live store theme version now: re-pin, revoke, unpublish.')
        takedown.add_argument('--version', required=True, type=int, dest='version_id', help='ThemeVersion id.')
        takedown.add_argument('--reason', required=True, help='Why (kept as the version\'s review note).')

        purge = sub.add_parser('purge_store', help="Offboarding: remove one store's own themes and their files.")
        purge.add_argument('--schema', required=True, help='The store schema name.')
        purge.add_argument('--dry-run', action='store_true', help='List what would be removed; change nothing.')
        purge.add_argument('--yes', action='store_true', help='Required to purge (anything but --dry-run).')
        purge.add_argument('--force-feature-on', action='store_true',
                           help="Purge even though the store's custom-themes feature is still on.")

        dev = sub.add_parser('dev', help='Watch themes/NAME and publish, install and pin on every save.')
        dev.add_argument('name')
        dev.add_argument('--schema', help='Store schema to pin each dev build to.')
        dev.add_argument('--once', action='store_true', help=argparse_hidden())

    def handle(self, *args, subcommand, **options):
        handler = getattr(self, 'handle_' + subcommand.replace('-', '_'))
        try:
            with schema_context(get_public_schema_name()):
                handler(**options)
        except ThemeError as error:
            raise CommandError(str(error))

    # --- subcommands ------------------------------------------------------------------------------------------

    def handle_keygen(self, key_id, tier, out, **_):
        if not KEY_ID_RE.fullmatch(key_id):
            raise CommandError('The key id may use only letters, digits, ".", "_" and "-" (at most 64 characters).')
        path = Path(out).expanduser()
        if path.exists():
            raise CommandError(f'{path} already exists; refusing to overwrite a key.')
        private_pem, public = generate_keypair()
        # New parent folders are private to the owner (an existing folder keeps its mode).
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, 'wb') as handle:
            handle.write(private_pem)
        self.stdout.write(f'Private key written to {path} (keep it in your secret store, never in git).')
        self.stdout.write('Add this to THEME_TRUSTED_KEYS on every environment that should accept it:')
        self.stdout.write(json.dumps({key_id: {'public_key': public, 'tier': tier}}))

    def handle_build(self, source, out=None, version=None, **_):
        manifest, package = build_package(source, version_override=version)
        out = Path(out or f'{manifest.name}-{manifest.version}.zip')
        out.write_bytes(package)
        self.stdout.write(f'Built {manifest.name}@{manifest.version} -> {out} ({len(package)} bytes)')

    def handle_publish(self, source, key, key_id, version=None, **_):
        manifest, package = build_package(source, version_override=version)
        signature = sign(Path(key).expanduser().read_bytes(), key_id, digest(package))
        get_store().put(manifest.name, manifest.version, package, signature)
        self.stdout.write(f'Published {manifest.name}@{manifest.version}')

    def handle_install(self, name, version, **_):
        services.install(name, version, user=services.system_actor())
        self.stdout.write(f'Installed {name}@{version}')

    def handle_approve(self, name, version, **_):
        services.approve(self._version(name, version), user=services.system_actor())
        self.stdout.write(f'Approved {name}@{version}')

    def handle_warm(self, **_):
        from multitenancy.models import Tenant
        from apps.themes.resolver import pinned_theme
        warmed, failed = set(), 0
        for tenant in Tenant.objects.exclude(schema_name=get_public_schema_name()):
            version = pinned_theme(tenant)
            if version is None or (version.theme.name, version.version) in warmed:
                continue
            try:
                get_cache().ensure(version)
                warmed.add((version.theme.name, version.version))
            except ThemeError as error:
                failed += 1
                self.stderr.write(f'Could not warm {version.theme.name}@{version.version}: {error}')
        self.stdout.write(f'Warmed {len(warmed)} theme version(s); {failed} failed.')
        if failed:
            raise CommandError('Some pinned theme versions are unavailable.')

    def handle_takedown(self, version_id, reason, **_):
        from apps.themes.operations import takedown
        result = takedown(version_id, user=services.system_actor(), reason=reason)
        for schema, outcome, to_version in result.repinned:
            self.stdout.write(f'Store {schema}: pin {outcome}' + (f' (now {to_version})' if to_version else ''))
        self.stdout.write(f'Revoked theme version {version_id}.')
        if not result.assets_removed:
            raise CommandError('The version is revoked, but its published assets could not be removed. '
                               'Run the takedown again.')
        self.stdout.write('Published assets removed.')

    def handle_purge_store(self, schema, dry_run=False, yes=False, force_feature_on=False, **_):
        from multitenancy.models import Tenant
        from apps.themes.operations import purge_store
        if not dry_run and not yes:
            raise CommandError('Refusing to purge without --yes (run with --dry-run first to see what would go).')
        tenant = Tenant.objects.filter(schema_name=schema).first()
        if tenant is None:
            raise CommandError(f'No store with schema {schema!r}.')
        try:
            plan = purge_store(tenant, user=services.system_actor(), dry_run=dry_run,
                               force_feature_on=force_feature_on)
        except NotAllowed as error:
            raise CommandError(str(error))
        verb = 'Would remove' if dry_run else 'Removed'
        for name, version in plan.versions:
            self.stdout.write(f'{verb} theme version {name}@{version}')
        self.stdout.write(f'{verb} {len(plan.jobs)} upload job(s) and {len(plan.quarantine_keys)} quarantined '
                          f'file(s); pin: {plan.pin}.')

    def handle_migrate_legacy(self, **_):
        pinned, already, missing = services.migrate_legacy(user=services.system_actor())
        self.stdout.write(f'Pinned {pinned} store(s); {already} already pinned; '
                          f'{missing} without an approved version of their theme.')

    def handle_dev(self, name, schema=None, once=False, **_):
        source = Path(settings.BASE_DIR) / 'themes' / name
        if not (source / 'theme.json').is_file():
            raise CommandError(f'No theme at {source}.')
        private_pem = ensure_dev_key()
        if not settings.THEME_TRUST_DEV_KEY:
            raise CommandError('THEME_TRUST_DEV_KEY is off (it is only on when DEBUG is): the dev key would not be '
                               'trusted. The dev loop is for local development only.')
        tenant = self._tenant(schema) if schema else None
        self.stdout.write(f'Watching {source} (Ctrl-C to stop).')
        snapshot = None
        try:
            while True:
                current = self._snapshot(source)
                if current != snapshot:
                    snapshot = current
                    try:
                        self._dev_release(source, private_pem, tenant)
                    except ThemeError as error:  # keep watching: the next save may fix it
                        self.stderr.write(f'Not published: {error}')
                if once:
                    return
                time.sleep(DEV_POLL_SECONDS)
        except KeyboardInterrupt:
            self.stdout.write('Stopped.')

    # --- helpers ----------------------------------------------------------------------------------------------

    def _version(self, name, version):
        check_name_version(name, version)
        found = ThemeVersion.objects.select_related('theme').filter(theme__name=name, version=version).first()
        if found is None:
            raise CommandError(f'{name}@{version} is not installed.')
        return found

    def _tenant(self, schema):
        from multitenancy.models import Tenant
        tenant = Tenant.objects.filter(schema_name=schema).first()
        if tenant is None or schema == get_public_schema_name():
            raise CommandError(f'No store with schema {schema!r}.')
        return tenant

    @staticmethod
    def _snapshot(source):
        entries = []
        for path in sorted(source.rglob('*')):
            if path.is_file():
                stat = path.stat()
                entries.append((str(path), stat.st_mtime_ns, stat.st_size))
        return tuple(entries)

    @staticmethod
    def _next_dev_version(name, base_version):
        taken = set(get_store().versions(name))
        for number in itertools.count(1):
            candidate = f'{base_version}-dev.{number}'
            if candidate not in taken:
                return candidate

    def _dev_release(self, source, private_pem, tenant):
        manifest, _ = build_package(source)
        version = self._next_dev_version(manifest.name, manifest.version.split('-')[0])
        manifest, package = build_package(source, version_override=version)
        if manifest.tier not in DEV_KEY_IDS:
            raise ThemeError(f'The dev loop publishes platform and partner themes only, not {manifest.tier}.')
        key_id = DEV_KEY_IDS[manifest.tier]
        get_store().put(manifest.name, version, package, sign(private_pem, key_id, digest(package)))
        actor = services.system_actor()
        theme_version = services.install(manifest.name, version, user=actor)
        services.approve(theme_version, user=actor)
        if tenant is not None:
            services.admin_pin(tenant, theme_version, user=actor)
        self.stdout.write(f'{time.strftime("%H:%M:%S")} published {manifest.name}@{version}'
                          + (f' and pinned {tenant.schema_name}' if tenant is not None else ''))


def argparse_hidden():
    import argparse
    return argparse.SUPPRESS

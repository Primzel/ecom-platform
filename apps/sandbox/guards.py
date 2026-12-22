"""
Safety checks the sandbox seeder runs before it writes anything.

Each check raises ``SeedRefused`` (a ``CommandError``, so the command exits non-zero).
Messages name settings and labels only, never a credential value.
"""
import re

from django.conf import settings
from django.core.management import CommandError
from django.db import connection
from django_tenants.utils import get_public_schema_name

# Stripe live secret, publishable and restricted keys. Other gateways add their own checks with their seeders.
LIVE_KEY_PATTERN = re.compile(r'^(sk|pk|rk)_live_', re.IGNORECASE)


class SeedRefused(CommandError):
    """The seeder will not run here."""


def explicitly_allowed():
    return getattr(settings, 'SANDBOX_SEED_ALLOWED', False) is True


def check_environment():
    """Run only with DEBUG on or SANDBOX_SEED_ALLOWED set explicitly."""
    if not (settings.DEBUG or explicitly_allowed()):
        raise SeedRefused('The sandbox seeder is off here. It runs only with DEBUG on or '
                          'SANDBOX_SEED_ALLOWED=true. Never set that in production.')


def check_schema(schema_name, public_allowed=False):
    """Store seeders never write to the public schema, and only to listed schemas when a list is set."""
    if schema_name == get_public_schema_name():
        if public_allowed:
            return
        raise SeedRefused('Refusing to seed store data into the public schema. Run it for one store: '
                          'manage.py tenant_command seed_sandbox --schema=<schema>')
    allowed = getattr(settings, 'SANDBOX_SEED_SCHEMAS', [])
    if allowed and schema_name.lower() not in allowed:
        raise SeedRefused('Schema "{}" is not listed in SANDBOX_SEED_SCHEMAS.'.format(schema_name))


def check_database_host(host=None, override=False):
    """
    Write only to a database host in SANDBOX_SEED_DB_HOSTS. ``override`` allows another host,
    and only when SANDBOX_SEED_ALLOWED is set explicitly (DEBUG alone is not enough).
    """
    if host is None:
        host = connection.settings_dict.get('HOST') or 'localhost'
    if host.strip().lower() in getattr(settings, 'SANDBOX_SEED_DB_HOSTS', []):
        return
    if override and explicitly_allowed():
        return
    raise SeedRefused('Database host "{}" is not listed in SANDBOX_SEED_DB_HOSTS.'.format(host))


def is_live_key(value):
    """True when a credential looks like a live (production) key."""
    return bool(value) and bool(LIVE_KEY_PATTERN.match(value.strip()))


def check_not_live(label, value):
    """Refuse a live-looking credential. ``label`` is the setting or field name; the value is never shown."""
    if is_live_key(value):
        raise SeedRefused('{} looks like a live key. The sandbox seeder only accepts test or sandbox '
                          'credentials.'.format(label))


def check_all(schema_name, public_allowed=False, db_host=None, override_db_host=False):
    """Every check that does not depend on credentials, environment first."""
    check_environment()
    check_schema(schema_name, public_allowed=public_allowed)
    check_database_host(db_host, override=override_db_host)

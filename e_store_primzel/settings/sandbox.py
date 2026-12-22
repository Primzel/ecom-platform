"""
Settings for the sandbox test-data seeder (``apps.sandbox``).

The seeder is off unless DEBUG is on or SANDBOX_SEED_ALLOWED is set explicitly.
Production must never set SANDBOX_SEED_ALLOWED.
"""
from .env_utils import env_bool, env_list

# Explicit allow switch for environments that run with DEBUG off (for example a hosted sandbox).
SANDBOX_SEED_ALLOWED = env_bool('SANDBOX_SEED_ALLOWED', False)

# Store schemas the seeder may write to, comma-separated. Empty means any store schema (never public).
SANDBOX_SEED_SCHEMAS = env_list('SANDBOX_SEED_SCHEMAS')

# Database hosts the seeder may write to. The default is local docker only; psql.primzel.com is the
# docker-compose service name. A hosted sandbox lists its own host here.
SANDBOX_SEED_DB_HOSTS = env_list('SANDBOX_SEED_DB_HOSTS', 'localhost,127.0.0.1,::1,psql.primzel.com')

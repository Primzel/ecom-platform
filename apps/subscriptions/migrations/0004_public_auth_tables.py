"""Create the shared auth tables on the public schema when they are missing.

Before the auth apps were in SHARED_APPS, `migrate_schemas --shared` still recorded their migrations as applied
on the public schema while the tenant router skipped every operation. So the public schema can have the
migrations recorded but no tables, and migrating again creates nothing. This creates whichever tables are
missing, in dependency order. It is idempotent, runs on the public schema only, and never drops anything.
"""
from django.db import migrations
from django_tenants.utils import get_public_schema_name

# Dependency order: Permission needs ContentType, Group needs Permission, User needs both, LogEntry needs User.
AUTH_MODELS = [
    ('contenttypes', 'ContentType'),
    ('auth', 'Permission'),
    ('auth', 'Group'),
    ('auth', 'User'),
    ('sessions', 'Session'),
    ('admin', 'LogEntry'),
]


def _auto_m2m_models(model):
    return [field.remote_field.through for field in model._meta.local_many_to_many
            if field.remote_field.through._meta.auto_created]


def create_missing_auth_tables(apps, schema_editor, schema_name):
    """Create the auth tables missing from `schema_name`; return the names of the tables created.

    The connection must already be on `schema_name`: the tables are created in its current schema.
    """
    connection = schema_editor.connection
    if connection.schema_name != schema_name:
        raise RuntimeError('Connection is on schema {!r}, not {!r}; refusing to create auth tables.'.format(
            connection.schema_name, schema_name))
    existing = set(connection.introspection.table_names())
    created = []
    for app_label, model_name in AUTH_MODELS:
        model = apps.get_model(app_label, model_name)
        through_models = _auto_m2m_models(model)
        if model._meta.db_table not in existing:
            orphans = [m._meta.db_table for m in through_models if m._meta.db_table in existing]
            if orphans:
                # create_model would fail on them; never drop data to recover. Needs a person to look.
                raise RuntimeError('Schema {!r} has {} but not {}; fix by hand.'.format(
                    schema_name, ', '.join(orphans), model._meta.db_table))
            schema_editor.create_model(model)  # also creates the auto M2M tables
            created.append(model._meta.db_table)
            created.extend(m._meta.db_table for m in through_models)
            continue
        for through in through_models:
            if through._meta.db_table not in existing:
                schema_editor.create_model(through)
                created.append(through._meta.db_table)
    return created


def forwards(apps, schema_editor):
    public = get_public_schema_name()
    if schema_editor.connection.schema_name != public:
        return []
    return create_missing_auth_tables(apps, schema_editor, public)


class Migration(migrations.Migration):
    dependencies = [
        ('subscriptions', '0003_event_tier_edited'),
        ('auth', '0012_alter_user_first_name_max_length'),
        ('contenttypes', '0002_remove_content_type_name'),
        ('sessions', '0001_initial'),
        ('admin', '0003_logentry_add_action_flag_choices'),
    ]

    operations = [
        # Reverse does nothing: auth tables are never dropped.
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]

"""System checks for the themes app."""
import os
from urllib.parse import urlparse

from django.conf import settings
from django.core.checks import Error, Tags, Warning, register
from django.db import DatabaseError


@register()
def check_store_tag_libraries(app_configs=None, **kwargs):
    """A store theme may only load a subset of what platform themes may load."""
    extra = sorted(set(settings.THEME_STORE_ALLOWED_TAG_LIBRARIES) - set(settings.THEME_ALLOWED_TAG_LIBRARIES))
    if not extra:
        return []
    return [Error(
        'THEME_STORE_ALLOWED_TAG_LIBRARIES must be a subset of THEME_ALLOWED_TAG_LIBRARIES; '
        f'not allowed for platform themes: {", ".join(extra)}.',
        id='themes.E001')]


def _file_path(parsed):
    return os.path.realpath(parsed.path) if parsed.path else ''


def _nested(a, b):
    return a == b or a.startswith(b.rstrip('/') + '/') or b.startswith(a.rstrip('/') + '/')


@register()
def check_quarantine_location(app_configs=None, **kwargs):
    """The quarantine holds unsigned, untrusted uploads: it must not overlap the signed theme store or any served path."""
    quarantine, store = urlparse(settings.THEME_QUARANTINE), urlparse(settings.THEME_STORE)
    problem = None
    if quarantine.scheme not in ('file', 's3'):
        problem = 'must be a file:// or s3:// URL'
    elif quarantine.scheme == 'file':
        path = _file_path(quarantine)
        if store.scheme == 'file' and _nested(path, _file_path(store)):
            problem = 'must not be, or be nested in or around, THEME_STORE'
        cache = os.path.realpath(str(getattr(settings, 'THEME_CACHE_DIR', '') or '')) \
            if getattr(settings, 'THEME_CACHE_DIR', '') else ''
        if cache and _nested(path, cache):
            problem = 'must not be, or be nested in or around, THEME_CACHE_DIR'
        for name in ('STATIC_ROOT', 'MEDIA_ROOT'):
            root = os.path.realpath(str(getattr(settings, name, '') or '')) if getattr(settings, name, '') else ''
            if root and (path == root or path.startswith(root.rstrip('/') + '/')):
                problem = f'must not be under {name}, which is web-served'
    elif quarantine.scheme == 's3' and store.scheme == 's3' and quarantine.netloc == store.netloc:
        q, s = quarantine.path.strip('/'), store.path.strip('/')
        if not q or not s or q == s or q.startswith(s + '/') or s.startswith(q + '/'):
            problem = 'must not share a bucket prefix with THEME_STORE'
    if not problem:
        return []
    return [Error(f'THEME_QUARANTINE {problem}.', id='themes.E002')]


@register(Tags.database)
def check_reserved_store_names(app_configs=None, databases=('default',), **kwargs):
    """Names `s<number>-...` belong to store themes. A platform or partner theme registered under one before the
    prefix was reserved could collide with a store's theme, so it should be renamed (reinstalled).

    A database check: it reads the registry, so it runs at migrate and `manage.py check --database default`, and is
    skipped by a plain `check` (Django passes databases=None), as Django's own database checks are."""
    if not databases or 'default' not in databases:
        return []
    from apps.themes.manifest import STORE_NAME_RE
    from apps.themes.models import Theme
    try:
        names = [name for name in Theme.objects.exclude(tier=Theme.TIER_STORE).filter(
            name__regex=STORE_NAME_RE.pattern).values_list('name', flat=True)]
    except DatabaseError:  # no database yet (first migrate, image build): nothing to check
        return []
    if not names:
        return []
    return [Warning(f'Platform or partner themes use names reserved for store themes: {", ".join(sorted(names))}.',
                    hint='Rename them: names starting with s<number>- are reserved for store themes.',
                    id='themes.W003')]


@register()
def check_review_sandbox_schema(app_configs=None, **kwargs):
    """Reviewers render other stores' submitted themes on the sandbox schema. It must be a dedicated store schema: the
    public schema renders no storefront, and pointing the sandbox at it signals a misconfiguration."""
    from django_tenants.utils import get_public_schema_name
    if getattr(settings, 'THEME_REVIEW_SANDBOX_SCHEMA', None) != get_public_schema_name():
        return []
    return [Warning('THEME_REVIEW_SANDBOX_SCHEMA is the public schema.',
                    hint='Set it to the dedicated ACME-TEST sandbox store schema (seed_sandbox).',
                    id='themes.W004')]

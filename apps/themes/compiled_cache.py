"""Compiled theme templates, per process, keyed by what the loader read.

ThemeTemplateLoader reads a template file on every request (as before) and looks the compiled Template up here by
(absolute path, SHA-256 of the text read, template class, engine). Only identical bytes at the same path, compiled by
the same class (StoreTierTemplate for store tier) and engine, reuse a compiled template, so a changed or tampered file is
compiled afresh and nothing stale is served. This is not django.template.loaders.cached.Loader, which keys by template
name and skips the read.

Compiled templates are shared between requests and shoppers. They hold no per-render state: Django keeps render state
in the Context (render_context), and the store render guard keeps the shopper, trusted roots and trusted objects on the
Context too (test_safe_template_owned.SharedCompiledTemplateTests).

A least-recently-used dict bounded by THEME_COMPILED_TEMPLATE_CACHE_SIZE, under a lock (gthread workers; under gevent
the lock is patched to a greenlet lock). A miss compiles outside the lock: two threads may compile the same file once
each, and either result is correct.
"""
import hashlib
import threading
from collections import OrderedDict

from django.conf import settings
from django.core.signals import setting_changed
from django.dispatch import receiver

_entries = OrderedDict()
_lock = threading.Lock()


def digest(text):
    """Content digest of a template's text (SHA-256: the fastest of the hashlib choices on a few KB here)."""
    return hashlib.sha256(text.encode('utf-8', 'surrogatepass')).digest()


def get(key):
    with _lock:
        value = _entries.get(key)
        if value is not None:
            _entries.move_to_end(key)
        return value


def put(key, value):
    limit = settings.THEME_COMPILED_TEMPLATE_CACHE_SIZE
    with _lock:
        if limit <= 0:
            _entries.clear()
            return
        _entries[key] = value
        _entries.move_to_end(key)
        while len(_entries) > limit:
            _entries.popitem(last=False)


def clear():
    with _lock:
        _entries.clear()


def size():
    with _lock:
        return len(_entries)


@receiver(setting_changed)
def _settings_changed(setting, **kwargs):
    """Compiling depends on settings (store tag libraries, builtins, TEMPLATES): an override starts afresh."""
    if setting.startswith('THEME_') or setting in ('TEMPLATES', 'INSTALLED_APPS', 'DEBUG'):
        clear()

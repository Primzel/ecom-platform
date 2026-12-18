"""Small helpers for reading settings from environment variables."""
import os

TRUE_VALUES = {'1', 'true', 'yes', 'on'}
FALSE_VALUES = {'0', 'false', 'no', 'off'}


def env_bool(name, default):
    """True/False from the environment; anything unrecognised, or unset, gives `default`."""
    value = os.getenv(name, '').strip().lower()
    if value in TRUE_VALUES:
        return True
    if value in FALSE_VALUES:
        return False
    return default


def env_list(name, default=''):
    """A comma-separated environment variable as a list of lower-cased, non-empty items."""
    return [item.strip().lower() for item in os.getenv(name, default).split(',') if item.strip()]

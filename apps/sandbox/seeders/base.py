"""Seeder protocol and the shared run context."""
from dataclasses import dataclass, field

from apps.sandbox.manifest import Manifest

PREFIX = 'ACME-TEST'
FULL = 'full'
MINIMAL = 'minimal'
PROFILES = (FULL, MINIMAL)


@dataclass
class Context:
    profile: str = FULL
    domestic_country: str = 'GB'
    manifest: Manifest = field(default_factory=Manifest)
    passwords: dict = field(default_factory=dict)  # email -> generated password, printed once by the command

    def wants(self, scenario):
        """Scenarios marked ``minimal`` run in both profiles; the rest only in ``full``."""
        return self.profile == FULL or scenario.get('minimal', False)


class Seeder:
    """One area of test data. ``seed`` is idempotent; ``reset`` deletes only rows this seeder owns."""
    name = ''
    depends_on = ()

    def preflight(self, ctx):
        """Checks that must pass before any seeder writes (for example, credential checks)."""

    def seed(self, ctx):
        raise NotImplementedError

    def reset(self, ctx):
        """Delete the rows this seeder owns. Returns {label: count}."""
        return {}

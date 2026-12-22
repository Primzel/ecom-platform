from django.apps import AppConfig


class SandboxConfig(AppConfig):
    """Test-data seeder for local and sandbox stores. It has no models."""
    name = 'apps.sandbox'
    label = 'sandbox'
    verbose_name = 'Sandbox test data'

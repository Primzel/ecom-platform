from django.apps import AppConfig
from django.db.models.signals import post_save


class MultitenancyConfig(AppConfig):
    name = 'multitenancy'

    def ready(self):
        from multitenancy.models import Domain
        from multitenancy.sites import create_site_for_domain
        post_save.connect(create_site_for_domain, sender=Domain, dispatch_uid='multitenancy.domain_site')

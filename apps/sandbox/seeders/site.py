"""
A django.contrib.sites row for each of this store's domains. Oscar looks the Site up by request host when it
places an order; a store created without one cannot take orders ("Site matching query does not exist").
"""
from django.contrib.sites.models import Site
from django.db import connection
from django_tenants.utils import get_tenant_domain_model

from apps.sandbox.seeders.base import Seeder


class SiteSeeder(Seeder):
    name = 'site'

    def seed(self, ctx):
        domains = get_tenant_domain_model().objects.filter(tenant=connection.tenant).values_list('domain', flat=True)
        for domain in domains:
            # Only this store's own domains; an existing row is never changed.
            Site.objects.get_or_create(domain=domain, defaults={'name': domain})
            ctx.manifest.add('site', domain, 'Site row so orders can be placed')

    # reset never deletes Site rows: they are shared configuration, not test data.

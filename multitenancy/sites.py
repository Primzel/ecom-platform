"""
Every store domain needs a django.contrib.sites row: SITE_ID is unset, so Oscar looks the Site up by request host
when it places an order, and a store without one fails with "Site matching query does not exist" (#70).

Site rows live in the shared public table and flat pages reference them, so rows are only ever created here:
an existing row is never changed and nothing is deleted.
"""
from django.contrib.sites.models import Site

SITE_NAME_MAX = Site._meta.get_field('name').max_length


def ensure_site(domain):
    """The Site for ``domain``, created if missing. Returns (site, created)."""
    return Site.objects.get_or_create(domain=domain, defaults={'name': domain[:SITE_NAME_MAX]})


def domains_without_site():
    from multitenancy.models import Domain
    return Domain.objects.exclude(domain__in=Site.objects.values('domain')).order_by('domain')


def create_site_for_domain(sender, instance, raw=False, **kwargs):
    """post_save on Domain. Fixture loading (raw) is left alone."""
    if not raw:
        ensure_site(instance.domain)

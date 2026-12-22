"""Turn a scenario link, e.g. ('category', 'Eggs'), into LinkTargetMixin fields. Seeded targets only."""
from django.contrib.flatpages.models import FlatPage
from oscar.core.loading import get_model

from apps.sandbox import scenarios
from apps.sandbox.seeders.base import PREFIX

Category = get_model('catalogue', 'Category')
Product = get_model('catalogue', 'Product')

FLAT_PAGE_PREFIX = '/acme-test/'


def seeded_category(name):
    root_name = scenarios.CATEGORIES[0]['path'][0]
    root = Category.get_root_nodes().filter(name=root_name).first()
    if root is None:
        return None
    return root.get_descendants().filter(name=name).order_by('path').first()


def link_fields(link):
    """{'link_type': ..., '<target field>': ...}, {} for no link, or None when the seeded target is missing."""
    if link is None:
        return {'link_type': ''}
    kind, key = link
    if kind == 'url':
        return {'link_type': 'url', 'link_url': key}
    if kind == 'category':
        target, field = seeded_category(key), 'link_category'
    elif kind == 'product':
        target = Product.objects.filter(upc=key).first() if key.startswith(PREFIX) else None
        field = 'link_product'
    elif kind == 'page':
        target = FlatPage.objects.filter(url=key).first() if key.startswith(FLAT_PAGE_PREFIX) else None
        field = 'link_page'
    else:
        raise ValueError('Unknown link type in scenarios: {}'.format(kind))
    if target is None:
        return None
    return {'link_type': kind, field: target}

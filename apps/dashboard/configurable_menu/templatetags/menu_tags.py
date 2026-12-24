"""Storefront navigation: {% menu_tree as menu_items %} gives the primary menu as a nested list;
{% footer_menu_tree as footer_menu %} gives the footer menu as columns and bottom links."""
from django import template
from django.core.cache import cache
from django.db import connection
from django_tenants.utils import get_public_schema_name
from oscar.core.loading import get_model

from apps.dashboard.configurable_menu.services import build_footer_tree, build_nav_tree

register = template.Library()
Menu = get_model('configurable_menu', 'PartnerConfigurableMenu')

CACHE_TIMEOUT = 15 * 60


def primary_menu_cache_key(menu):
    # The schema keeps stores apart; the version changes on every menu edit.
    return 'menus:{}:primary:{}'.format(connection.schema_name, menu.version)


@register.simple_tag(name='menu_tree')
def menu_tree():
    menu = Menu.objects.filter(is_primary=True).first()
    if menu is None:
        return []
    key = primary_menu_cache_key(menu)
    tree = cache.get(key)
    if tree is None:
        tree = build_nav_tree(menu)
        cache.set(key, tree, CACHE_TIMEOUT)
    return tree


def footer_menu_cache_key(menu):
    # The schema keeps stores apart; the version changes on every menu edit.
    return 'menus:{}:footer:{}'.format(connection.schema_name, menu.version)


@register.simple_tag(name='footer_menu_tree')
def footer_menu_tree():
    """The footer menu as {'columns': [...], 'links': [...]}; both empty when the store has no footer menu."""
    if connection.schema_name == get_public_schema_name():
        return {'columns': [], 'links': []}  # The public schema has no tenant tables.
    menu = Menu.objects.filter(is_footer=True).first()
    if menu is None:
        return {'columns': [], 'links': []}
    key = footer_menu_cache_key(menu)
    tree = cache.get(key)
    if tree is None:
        tree = build_footer_tree(menu)
        cache.set(key, tree, CACHE_TIMEOUT)
    return tree


@register.filter(name='menu_rows')
def menu_rows(items, size=3):
    """Split a list into rows of `size`, for grid layouts such as the eggs theme's mega-menu."""
    items = list(items or [])
    size = max(int(size or 3), 1)
    return [items[start:start + size] for start in range(0, len(items), size)]

"""Footer settings for the eggs storefront footer. Never changes or deletes a store's own footer settings."""
from django.core.cache import cache
from django.db import transaction
from oscar.core.loading import get_model

from apps.dashboard.settings.footer_services import cache_key
from apps.dashboard.settings.models import FooterSettings
from apps.sandbox import scenarios
from apps.sandbox.seeders.base import PREFIX, Seeder

Menu = get_model('configurable_menu', 'PartnerConfigurableMenu')


class FooterSeeder(Seeder):
    name = 'footer'
    depends_on = ('menus',)

    def seed(self, ctx):
        row = FooterSettings.current()
        if row is not None and not row.copyright_text.startswith(PREFIX):
            ctx.manifest.add('footer', 'footer settings', 'store has its own footer settings', status='skipped')
            return
        if Menu.objects.filter(is_footer=True).exclude(title__startswith=PREFIX).exists():
            ctx.manifest.add('footer', 'footer settings', 'store has its own footer menu', status='skipped')
            return
        FooterSettings.objects.update_or_create(pk=FooterSettings.SINGLETON_PK, defaults=dict(scenarios.FOOTER))
        transaction.on_commit(lambda: cache.delete(cache_key()))
        ctx.manifest.add('footer', 'footer settings', 'Promise boxes, social links, contact and payment labels')

    def reset(self, ctx):
        rows = FooterSettings.objects.filter(copyright_text__startswith=PREFIX)
        count = rows.count()
        rows.delete()
        transaction.on_commit(lambda: cache.delete(cache_key()))
        return {'footer settings': count}

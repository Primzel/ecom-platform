from django.apps import AppConfig
from django.db.models.signals import post_migrate
from django.utils.translation import gettext_lazy as _


class SubscriptionsConfig(AppConfig):
    name = 'apps.subscriptions'
    label = 'subscriptions'
    verbose_name = _('Tiers and subscriptions')
    default_auto_field = 'django.db.models.AutoField'

    def ready(self):
        from apps.subscriptions import signals
        from apps.subscriptions.sync import sync_on_migrate
        signals.connect_guards()
        post_migrate.connect(sync_on_migrate, sender=self, dispatch_uid='subscriptions_sync')

"""The announcement bar in the eggs top bar: bar settings and ACME-TEST messages, placed before the store's own."""
from django.core.cache import cache
from django.db import transaction
from django.utils import timezone

from apps.dashboard.announcements import services
from apps.dashboard.announcements.models import BAR_PK, MAX_MESSAGES, AnnouncementBar, AnnouncementMessage
from apps.sandbox import scenarios
from apps.sandbox.seeders.banners import days_from
from apps.sandbox.seeders.base import PREFIX, Seeder
from apps.sandbox.seeders.links import link_fields

TARGET_FIELDS = tuple(AnnouncementMessage.TARGET_FIELDS.values())
SETTINGS = ('show_messages', 'autoplay', 'interval_seconds', 'style')


class AnnouncementsSeeder(Seeder):
    name = 'announcements'
    depends_on = ('catalogue',)

    def seed(self, ctx):
        now = timezone.now()
        bar = AnnouncementBar.current() or AnnouncementBar(pk=BAR_PK)
        for name in SETTINGS:
            setattr(bar, name, scenarios.ANNOUNCEMENT_BAR[name])
        bar.save()
        ctx.manifest.add('announcement bar', 'settings', scenarios.ANNOUNCEMENT_BAR['purpose'])

        own = list(AnnouncementMessage.objects.filter(bar=bar).exclude(text__startswith=PREFIX)
                   .order_by('position', 'pk'))
        room = MAX_MESSAGES - len(own)
        seeded = []
        for spec in scenarios.ANNOUNCEMENTS:
            if not ctx.wants(spec):
                continue
            key = spec['text'][:40]
            if len(seeded) >= room:
                # Never delete the store's own messages to make room.
                ctx.manifest.add('announcement', key, 'bar is full ({} messages)'.format(MAX_MESSAGES),
                                 status='skipped')
                continue
            fields = link_fields(spec['link'])
            if fields is None:
                ctx.manifest.add('announcement', key, 'link target not seeded', status='skipped')
                continue
            values = dict({field: '' if field == 'link_url' else None for field in TARGET_FIELDS}, **fields)
            values.update(is_visible=spec['visible'], starts_at=days_from(now, spec.get('starts_in_days')),
                          ends_at=days_from(now, spec.get('ends_in_days')))
            message, _ = AnnouncementMessage.objects.update_or_create(bar=bar, text=spec['text'], defaults=values)
            seeded.append(message)
            ctx.manifest.add('announcement', key, spec['purpose'])
        # Seeded messages first, in scenario order; the store's own keep their order after them.
        for position, message in enumerate(seeded + own):
            if message.position != position:
                AnnouncementMessage.objects.filter(pk=message.pk).update(position=position)
        bar.save()  # new version, so an open editor reloads instead of overwriting
        transaction.on_commit(lambda: cache.delete(services.cache_key()))

    def reset(self, ctx):
        messages = AnnouncementMessage.objects.filter(text__startswith=PREFIX)
        count = messages.count()
        messages.delete()
        transaction.on_commit(lambda: cache.delete(services.cache_key()))
        return {'announcement messages': count}

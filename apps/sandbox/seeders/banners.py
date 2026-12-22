"""Banners and their slides: the eggs home-page slider ('main-banner') and a banner no theme shows."""
import datetime

from django.core.files.base import ContentFile
from django.db import transaction
from django.utils import timezone
from oscar.core.loading import get_model

from apps.sandbox import scenarios
from apps.sandbox.seeders.base import PREFIX, Seeder
from apps.sandbox.seeders.catalogue import png_bytes
from apps.sandbox.seeders.links import link_fields

Banner = get_model('banners', 'Banner')
Slide = get_model('banners', 'BannerImage')

TARGET_FIELDS = tuple(Slide.TARGET_FIELDS.values())
DESKTOP_SIZE, MOBILE_SIZE = (1600, 500), (800, 600)


class BannersSeeder(Seeder):
    name = 'banners'
    depends_on = ('catalogue',)

    def seed(self, ctx):
        now = timezone.now()
        for spec in scenarios.BANNERS:
            if ctx.wants(spec):
                self.seed_banner(ctx, spec, now)

    def seed_banner(self, ctx, spec, now):
        banner = Banner.objects.filter(title=spec['title']).first()
        status = 'ok'
        if banner is None:
            slug = spec['slug']
            if Banner.objects.filter(slug=slug).exists():
                # Another banner owns this placement: never replace a store's own banner.
                slug, status = 'acme-test-{}'.format(slug), 'slug taken'
            banner = Banner.objects.create(title=spec['title'], slug=slug)
        elif banner.slug != spec['slug']:
            status = 'slug taken'
        # Slides are keyed by their index in the full scenario list, so positions are stable across profiles.
        for position, slide_spec in enumerate(spec['slides']):
            if not ctx.wants(slide_spec):
                continue
            fields = link_fields(slide_spec['link'])
            if fields is None:
                ctx.manifest.add('slide', slide_spec['heading'][:40], 'link target not seeded', status='skipped')
                continue
            values = dict({field: '' if field == 'link_url' else None for field in TARGET_FIELDS}, **fields)
            values.update(
                heading=slide_spec['heading'][:120], subheading=slide_spec['subheading'][:255],
                button_text=slide_spec['button_text'], alt_text='ACME-TEST slide {}'.format(position + 1),
                color=slide_spec['color'], text_color=slide_spec['text_color'], is_visible=slide_spec['visible'],
                starts_at=days_from(now, slide_spec.get('starts_in_days')),
                ends_at=days_from(now, slide_spec.get('ends_in_days')))
            slide, _ = Slide.objects.update_or_create(banner=banner, position=position, defaults=values)
            changed = []
            if slide_spec['image'] and not slide.image:
                set_png(slide.image, slide_spec, position, slide_spec['color'], DESKTOP_SIZE, 'desktop')
                changed.append('image')
            if slide_spec['mobile_image'] and not slide.mobile_image:
                set_png(slide.mobile_image, slide_spec, position, slide_spec['color'], MOBILE_SIZE, 'mobile')
                changed.append('mobile_image')
            if not slide_spec['image'] and slide.image:
                slide.image = None
                changed.append('image')
            if changed:
                slide.save(update_fields=changed)
        banner.touch()
        ctx.manifest.add('banner', '{} ({})'.format(spec['title'], banner.slug), spec['purpose'], status=status)

    def reset(self, ctx):
        banners = Banner.objects.filter(title__startswith=PREFIX)
        slides = Slide.objects.filter(banner__in=banners)
        files = [f for slide in slides for f in (slide.image, slide.mobile_image) if f]
        # Files are removed only once the deletion commits, so a cancelled reset keeps them.
        transaction.on_commit(lambda: [f.delete(save=False) for f in files])
        counts = {'banner slides': slides.count(), 'banners': banners.count()}
        banners.delete()
        return counts


def days_from(now, days):
    return None if days is None else now + datetime.timedelta(days=days)


def set_png(field, spec, position, color, size, kind):
    label = 'ACME-TEST slide {} ({})'.format(position + 1, kind)
    field.save('acme-test-slide-{}-{}.png'.format(position + 1, kind),
               ContentFile(png_bytes(label, color, size)), save=False)

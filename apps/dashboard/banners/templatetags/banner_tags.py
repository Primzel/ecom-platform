import logging

from django import template
from django.template.loader import render_to_string
from django.utils import timezone
from oscar.core.loading import get_model

from apps.dashboard.banners import services

logger = logging.getLogger(__name__)
register = template.Library()

Banner = get_model('banners', 'Banner')


@register.simple_tag(takes_context=True)
def render_banner(context, banner_slug):
    """The banner with this slug, showing only the slides that are live now. Renders nothing otherwise."""
    try:
        banner = Banner.objects.get(slug=banner_slug)
    except Banner.DoesNotExist:
        logger.debug('No banner with slug %s', banner_slug)
        return ''
    slides = services.live_slides(banner, timezone.now())
    if not slides:
        return ''
    return render_to_string('banners/banner.html', {'banner': banner, 'slides': slides},
                            request=context.get('request'))

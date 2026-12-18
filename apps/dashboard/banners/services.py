"""Reads and writes for banners and their slides. Views stay thin; every rule lives here.

Slide lookups are always scoped to the banner given by the caller. Slide mutations lock the banner row,
check the editor's version (409 on mismatch) and bump it.
"""
import logging

from django import forms
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.db.models import Max
from django.utils.translation import gettext as _, gettext_lazy
from oscar.core.loading import get_model

from apps.dashboard.ajax import ActionError, ConflictError, InvalidData, form_errors  # noqa: F401 (re-exported)
from apps.dashboard.banners.forms import HEX_COLOR, BannerForm, SlideDataForm

Banner = get_model('banners', 'Banner')
Slide = get_model('banners', 'BannerImage')

audit_logger = logging.getLogger('primzel.audit')

MAX_IMAGE_BYTES = 5 * 1024 * 1024
IMAGE_FORMATS = {'JPEG', 'PNG', 'WEBP'}
IMAGE_KINDS = {'desktop': 'image', 'mobile': 'mobile_image'}
# Where themes show a banner, by slug. Shown as a badge in the dashboard.
PLACEMENTS = {'main-banner': gettext_lazy('Home page')}
DEFAULT_COLOR, DEFAULT_TEXT_COLOR = '#FFFFFF', '#222222'


class StaleBannerError(ConflictError):
    message = gettext_lazy('This banner was changed by someone else; it has been reloaded.')


def audit(action, user, banner_id, slide_id=None):
    # Ids only: no text, file names or URLs in logs.
    audit_logger.info('banner_audit action=%s banner_id=%s slide_id=%s user_id=%s schema=%s', action, banner_id,
                      slide_id if slide_id is not None else '-', getattr(user, 'pk', None), connection.schema_name)


def _require_staff(user):
    """Data-layer authorisation, in addition to the views': allow active staff only, deny everything else."""
    if user is None or not (user.is_authenticated and user.is_active and user.is_staff):
        raise PermissionDenied


def _lock_banner(banner_id, version):
    banner = Banner.objects.select_for_update().get(pk=banner_id)
    if version is None or version != banner.version:
        raise StaleBannerError()
    return banner


def _get_slide(banner, slide_id):
    return Slide.objects.get(pk=slide_id, banner=banner)


def _slides(banner):
    return (Slide.objects.filter(banner=banner).order_by('position', 'pk')
            .select_related('link_category', 'link_product', 'link_page'))


def _iso(value):
    return value.isoformat() if value else None


def safe_color(value, default):
    """Colours go into a style attribute: only plain hex values get through."""
    return value if value and HEX_COLOR.match(value) else default


# ---------- reads ----------

def serialize_slide(slide, at):
    url = slide.get_link_url()
    target = slide.get_link_target()
    return {
        'id': slide.pk,
        'heading': slide.heading,
        'subheading': slide.subheading,
        'button_text': slide.button_text,
        'alt_text': slide.alt_text,
        'link_type': slide.link_type,
        'target_id': target.pk if target is not None and slide.link_type != Slide.LINK_URL else None,
        'target_label': slide.get_target_label(),
        'link_url': slide.link_url,
        'url': url,
        'broken': bool(slide.link_type) and url is None,
        'color': slide.color,
        'text_color': slide.text_color,
        'visible': slide.is_visible,
        'starts_at': _iso(slide.starts_at),
        'ends_at': _iso(slide.ends_at),
        'status': slide.status(at),
        'image_url': slide.image.url if slide.image else None,
        'mobile_image_url': slide.mobile_image.url if slide.mobile_image else None,
        'legacy_content': slide.legacy_content,
    }


def serialize_banner(banner, at):
    return {'version': banner.version, 'slides': [serialize_slide(slide, at) for slide in _slides(banner)]}


def live_slides(banner, at):
    """What customers see at `at`: live slides in order, ready for banners/banner.html."""
    result = []
    for slide in _slides(banner):
        if not slide.is_live(at):
            continue
        result.append({
            'heading': slide.heading,
            'subheading': slide.subheading,
            'button_text': slide.button_text,
            'url': slide.get_link_url() if slide.button_text else None,
            'image_url': slide.image.url,
            'mobile_image_url': slide.mobile_image.url if slide.mobile_image else None,
            'alt': slide.alt_text or slide.heading,
            'color': safe_color(slide.color, DEFAULT_COLOR),
            'text_color': safe_color(slide.text_color, DEFAULT_TEXT_COLOR),
        })
    return result


def banner_summaries(at):
    summaries = []
    for banner in Banner.objects.prefetch_related('images').order_by('title', 'pk'):
        slides = list(banner.images.all())
        live = [slide for slide in slides if slide.is_live(at)]
        thumbnail = next((slide for slide in live + slides if slide.image), None)
        summaries.append({
            'banner': banner,
            'slide_count': len(slides),
            'live_count': len(live),
            'thumbnail_url': thumbnail.image.url if thumbnail else None,
            'placement': PLACEMENTS.get(banner.slug),
        })
    return summaries


# ---------- banners ----------

def create_banner(data, user):
    _require_staff(user)
    form = BannerForm({'title': data.get('title') or ''})
    if not form.is_valid():
        raise InvalidData(form_errors(form))
    banner = form.save()
    audit('banner_created', user, banner.pk)
    return banner


def rename_banner(banner_id, data, user):
    _require_staff(user)
    with transaction.atomic():
        banner = Banner.objects.select_for_update().get(pk=banner_id)
        form = BannerForm({'title': data.get('title') or ''}, instance=banner)
        if not form.is_valid():
            raise InvalidData(form_errors(form))
        form.save()
    audit('banner_renamed', user, banner_id)
    return banner


def delete_banner(banner_id, user):
    _require_staff(user)
    with transaction.atomic():
        banner = Banner.objects.select_for_update().get(pk=banner_id)
        count = Slide.objects.filter(banner=banner).count()
        banner.delete()
    audit('banner_deleted', user, banner_id)
    return count


# ---------- slides ----------

def create_slide(banner_id, version, user):
    """A new, empty slide at the end. Hidden until staff fill it in and switch it on."""
    _require_staff(user)
    with transaction.atomic():
        banner = _lock_banner(banner_id, version)
        last = Slide.objects.filter(banner=banner).aggregate(last=Max('position'))['last']
        slide = Slide.objects.create(banner=banner, position=0 if last is None else last + 1, is_visible=False)
        banner.touch()
        slide.banner = banner  # the touched banner: callers read the new version from it
    audit('slide_created', user, banner_id, slide.pk)
    return slide


def update_slide(banner_id, slide_id, version, data, user):
    _require_staff(user)
    with transaction.atomic():
        banner = _lock_banner(banner_id, version)
        slide = _get_slide(banner, slide_id)
        form = SlideDataForm(data, instance=slide)
        if not form.is_valid():
            raise InvalidData(form_errors(form))
        slide = form.save()
        banner.touch()
        slide.banner = banner
    audit('slide_updated', user, banner_id, slide_id)
    return slide


def reorder_slides(banner_id, version, order, user):
    _require_staff(user)
    if not isinstance(order, list) or not all(type(slide_id) is int for slide_id in order):
        raise ActionError(_('Invalid slide order.'))
    with transaction.atomic():
        banner = _lock_banner(banner_id, version)
        current = set(Slide.objects.filter(banner=banner).values_list('pk', flat=True))
        if len(order) != len(set(order)) or set(order) != current:
            raise ActionError(_('The order must list every slide of this banner exactly once.'))
        for position, slide_id in enumerate(order):
            Slide.objects.filter(pk=slide_id, banner=banner).update(position=position)
        banner.touch()
    audit('slides_reordered', user, banner_id)
    return banner.version


def delete_slide(banner_id, slide_id, version, user):
    _require_staff(user)
    with transaction.atomic():
        banner = _lock_banner(banner_id, version)
        _get_slide(banner, slide_id).delete()
        banner.touch()
    audit('slide_deleted', user, banner_id, slide_id)
    return banner.version


def _check_image(image):
    if image.size > MAX_IMAGE_BYTES:
        raise InvalidData({'image': [_('Images must be 5 MB or smaller.')]})
    try:
        checked = forms.ImageField().clean(image)  # Pillow check; rewinds the file afterwards
    except ValidationError as error:
        raise InvalidData({'image': error.messages})
    if getattr(getattr(checked, 'image', None), 'format', None) not in IMAGE_FORMATS:
        raise InvalidData({'image': [_('Use a JPEG, PNG or WebP image.')]})


def set_slide_image(banner_id, slide_id, version, kind, image, user):
    """Replace the desktop or mobile image with an upload, or remove it when `image` is None.
    Old files stay in storage (retention); only the reference changes."""
    _require_staff(user)
    field = IMAGE_KINDS.get(kind)
    if field is None:
        raise InvalidData({'kind': [_('Unknown image kind.')]})
    with transaction.atomic():
        banner = _lock_banner(banner_id, version)
        slide = _get_slide(banner, slide_id)
        if image is not None:
            _check_image(image)
            setattr(slide, field, image)
            action = 'slide_image_uploaded'
        else:
            setattr(slide, field, None)
            action = 'slide_image_removed'
        slide.save(update_fields=[field])
        banner.touch()
        slide.banner = banner
    audit(action, user, banner_id, slide_id)
    return slide

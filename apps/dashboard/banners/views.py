"""Banners dashboard: list page, editor page, JSON API, image upload and preview. Staff only."""
from django.core.exceptions import PermissionDenied
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.utils.decorators import method_decorator
from django.utils.translation import gettext as _
from django.views import View
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.views.generic import DetailView, TemplateView
from oscar.core.loading import get_model

from apps.dashboard.ajax import ConflictError, InvalidData, JsonApiView, StaffRequiredMixin, error_response
from apps.dashboard.banners import services

Banner = get_model('banners', 'Banner')
Slide = get_model('banners', 'BannerImage')

NS = 'dashboard:dashboard_banners:'


def preview_time(value):
    """The `at` query value as a naive date-time (USE_TZ is off), or now when missing or invalid."""
    try:
        at = parse_datetime(value or '')
    except ValueError:
        at = None
    if at is None:
        return timezone.now()
    return timezone.make_naive(at) if timezone.is_aware(at) else at


class BannerListView(StaffRequiredMixin, TemplateView):
    template_name = 'banners/dashboard/banner_list.html'

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['summaries'] = services.banner_summaries(timezone.now())
        ctx['strings'] = {
            'confirmDelete': _('Delete "%(title)s" and its %(count)s slides? This cannot be undone.'),
            'confirmDeletePlaced': _('"%(title)s" is used on: %(placement)s. That page will show no banner. '
                                     'Delete it and its %(count)s slides?'),
            'failed': _('Something went wrong. Please try again.'),
        }
        return ctx


class BannerCreateView(JsonApiView):
    http_method_names = ['get', 'post']

    def get(self, request):
        # The old "New banner" page: banners are now created from the list.
        return redirect(NS + 'banner-list', permanent=True)

    def handle(self, request, data):
        banner = services.create_banner(data, request.user)
        return {'id': banner.pk, 'url': banner.get_absolute_url()}


class BannerUpdateView(JsonApiView):
    def handle(self, request, data, banner_id):
        banner = services.rename_banner(banner_id, data, request.user)
        return {'id': banner.pk, 'title': banner.title}


class BannerDeleteView(JsonApiView):
    def handle(self, request, data, banner_id):
        return {'deleted_slides': services.delete_banner(banner_id, request.user)}


class BannerEditorView(StaffRequiredMixin, DetailView):
    template_name = 'banners/dashboard/banner_editor.html'
    model = Banner
    pk_url_kwarg = 'banner_id'
    context_object_name = 'banner'

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['placement'] = services.PLACEMENTS.get(self.object.slug)
        ctx['link_types'] = Slide.LINK_TYPE_CHOICES
        ctx['target_types'] = [(value, label) for value, label in Slide.LINK_TYPE_CHOICES if value != Slide.LINK_URL]
        ctx['image_fields'] = [
            ('desktop', _('Desktop image'), _('Needed to go live. JPEG, PNG or WebP, up to 5 MB. Recommended 1920×600.')),
            ('mobile', _('Mobile image'), _('Optional, for small screens. Recommended 800×800.')),
        ]
        ctx['strings'] = {
            'types': {value: str(label) for value, label in Slide.LINK_TYPE_CHOICES},
            'statuses': {'live': _('Live'), 'scheduled': _('Scheduled'), 'ended': _('Ended'), 'hidden': _('Hidden'),
                         'no_image': _('No image')},
            'from': _('from %(time)s'),
            'broken': _('Broken link'),
            'untitled': _('Untitled'),
            'empty': _('No slides yet. Add your first slide.'),
            'saved': _('Saved'),
            'created': _('Slide added'),
            'reordered': _('Reordered'),
            'deleted': _('Deleted'),
            'imageSaved': _('Image uploaded'),
            'imageRemoved': _('Image removed'),
            'confirmRemoveImage': _('Remove this image?'),
            'confirmDelete': _('Delete "%(label)s"?'),
            'stale': _('This banner was changed by someone else; it has been reloaded.'),
            'fixErrors': _('Please fix the highlighted fields.'),
            'forbidden': _('You are not allowed to change banners.'),
            'failed': _('Something went wrong; the banner has been reloaded.'),
            'badType': _('Use a JPEG, PNG or WebP image.'),
            'tooBig': _('Images must be 5 MB or smaller.'),
            'actions': {'moveUp': _('Move up'), 'moveDown': _('Move down'), 'delete': _('Delete'),
                        'more': _('More actions')},
        }
        return ctx


class SlideListView(JsonApiView):
    """GET: the banner's slides for the editor. POST: add an empty, hidden slide at the end."""
    http_method_names = ['get', 'post']

    def get(self, request, banner_id):
        return JsonResponse(services.serialize_banner(get_object_or_404(Banner, pk=banner_id), timezone.now()))

    def handle(self, request, data, banner_id):
        slide = services.create_slide(banner_id, data.get('version'), request.user)
        return {'slide': {'id': slide.pk}}


class SlideUpdateView(JsonApiView):
    def handle(self, request, data, banner_id, slide_id):
        services.update_slide(banner_id, slide_id, data.get('version'), data, request.user)
        return {'slide': {'id': slide_id}}


class SlideReorderView(JsonApiView):
    def handle(self, request, data, banner_id):
        services.reorder_slides(banner_id, data.get('version'), data.get('order'), request.user)
        return {'ok': True}


class SlideDeleteView(JsonApiView):
    def handle(self, request, data, banner_id, slide_id):
        services.delete_slide(banner_id, slide_id, data.get('version'), request.user)
        return {'ok': True}


class SlideImageView(StaffRequiredMixin, View):
    """Multipart: `version`, `kind` (desktop|mobile), and `file` to upload or `remove=1` to remove."""
    http_method_names = ['post']

    def post(self, request, banner_id, slide_id):
        image = request.FILES.get('file')
        if image is None and request.POST.get('remove') != '1':
            return error_response(_('Choose an image to upload.'), 400)
        try:
            services.set_slide_image(banner_id, slide_id, request.POST.get('version'), request.POST.get('kind'),
                                     image, request.user)
        except InvalidData as error:
            return JsonResponse({'errors': error.errors}, status=400)
        except ConflictError as error:
            return error_response(error.message, 409)
        except (Banner.DoesNotExist, Slide.DoesNotExist):
            raise Http404
        return JsonResponse({'slide': {'id': slide_id}})


@method_decorator(xframe_options_sameorigin, name='dispatch')
class BannerPreviewView(StaffRequiredMixin, DetailView):
    template_name = 'banners/dashboard/banner_preview.html'
    model = Banner
    pk_url_kwarg = 'banner_id'
    context_object_name = 'banner'

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['slides'] = services.live_slides(self.object, preview_time(self.request.GET.get('at')))
        return ctx


def legacy_redirect(request, banner_id, pk=None):
    """Old slide form pages. Staff only, like every other view here."""
    user = request.user
    if not (user.is_authenticated and user.is_active and user.is_staff):
        raise PermissionDenied
    return redirect(NS + 'banner-editor', banner_id=banner_id, permanent=True)

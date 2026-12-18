"""Navigation menu dashboard: list page, editor page, JSON API, link search and preview. Staff only."""
import json

from django.core.exceptions import BadRequest, PermissionDenied
from django.db.models import Count
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.utils.decorators import method_decorator
from django.utils.translation import gettext as _
from django.views import View
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.views.generic import DetailView, TemplateView
from oscar.core.loading import get_model

from apps.dashboard.configurable_menu import services

Menu = get_model('configurable_menu', 'PartnerConfigurableMenu')
MenuItem = get_model('configurable_menu', 'PartnerConfigurableMenuItem')
Category = get_model('catalogue', 'Category')
Product = get_model('catalogue', 'Product')
FlatPage = get_model('flatpages', 'FlatPage')

SEARCH_LIMIT = 20


class StaffRequiredMixin:
    """Deny by default. Enforced here as well as by the dashboard URL permissions."""

    def dispatch(self, request, *args, **kwargs):
        user = request.user
        if not (user.is_authenticated and user.is_active and user.is_staff):
            raise PermissionDenied
        return super().dispatch(request, *args, **kwargs)


def parse_json(request):
    try:
        data = json.loads(request.body.decode('utf-8') or '{}')
    except (UnicodeDecodeError, ValueError):
        raise BadRequest(_('The request body is not valid JSON.'))
    if not isinstance(data, dict):
        raise BadRequest(_('The request body must be a JSON object.'))
    return data


def optional_id(value):
    if value in (None, ''):
        return None
    if isinstance(value, bool):
        raise BadRequest(_('Invalid id.'))
    try:
        return int(value)
    except (TypeError, ValueError):
        raise BadRequest(_('Invalid id.'))


def error_response(message, status):
    return JsonResponse({'errors': {'__all__': [str(message)]}}, status=status)


class JsonApiView(StaffRequiredMixin, View):
    """POST-only JSON endpoint. Subclasses implement handle(request, data, **url_kwargs) -> dict."""
    http_method_names = ['post']

    def post(self, request, *args, **kwargs):
        try:
            return JsonResponse(self.handle(request, parse_json(request), **kwargs))
        except BadRequest as error:
            return error_response(error, 400)
        except services.InvalidData as error:
            return JsonResponse({'errors': error.errors}, status=400)
        except services.MoveError as error:
            return error_response(error, 400)
        except services.StaleMenuError:
            return error_response(_('This menu was changed by someone else; it has been reloaded.'), 409)
        except (Menu.DoesNotExist, MenuItem.DoesNotExist):
            raise Http404

    def handle(self, request, data, **kwargs):
        raise NotImplementedError


class MenuListView(StaffRequiredMixin, TemplateView):
    template_name = 'oscar/dashboard/configurable_menu/menu_list.html'

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['menus'] = Menu.objects.annotate(item_count=Count('menu')).order_by('-is_primary', 'title')
        ctx['strings'] = {
            'confirmDelete': _('Delete the menu "%(title)s" and all its items? This cannot be undone.'),
            'confirmDeletePrimary': _('"%(title)s" is the primary menu. Deleting it leaves the store without a '
                                      'menu. Delete it and all its items?'),
            'failed': _('Something went wrong. Please try again.'),
        }
        return ctx


class MenuCreateView(JsonApiView):
    def handle(self, request, data):
        menu = services.create_menu(data, request.user)
        return {'id': menu.pk, 'url': menu.get_absolute_url()}


class MenuUpdateView(JsonApiView):
    def handle(self, request, data, menu_id):
        menu = services.update_menu(menu_id, data, request.user)
        return {'id': menu.pk, 'title': menu.title, 'is_primary': menu.is_primary}


class MenuDeleteView(JsonApiView):
    def handle(self, request, data, menu_id):
        return {'deleted_items': services.delete_menu(menu_id, request.user)}


class MenuEditorView(StaffRequiredMixin, DetailView):
    template_name = 'oscar/dashboard/configurable_menu/menu_editor.html'
    model = Menu
    pk_url_kwarg = 'menu_id'
    context_object_name = 'menu'

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['link_types'] = MenuItem.LINK_TYPE_CHOICES
        ctx['target_types'] = [(value, label) for value, label in MenuItem.LINK_TYPE_CHOICES
                               if value != MenuItem.LINK_URL]
        ctx['strings'] = {
            'types': {value: str(label) for value, label in MenuItem.LINK_TYPE_CHOICES},
            'hidden': _('Hidden'),
            'broken': _('Broken link'),
            'empty': _('No items yet. Add your first item.'),
            'newItem': _('New item'),
            'editItem': _('Edit item'),
            'saved': _('Saved'),
            'created': _('Item added'),
            'moved': _('Moved'),
            'deleted': _('Deleted'),
            'imageSaved': _('Image saved'),
            'imageRemoved': _('Image removed'),
            'confirmRemoveImage': _('Remove this image?'),
            'stale': _('This menu was changed by someone else; it has been reloaded.'),
            'fixErrors': _('Please fix the highlighted fields.'),
            'forbidden': _('You are not allowed to change menus.'),
            'failed': _('Something went wrong; the menu has been reloaded.'),
            'confirmDelete': _('Delete "%(label)s"?'),
            'confirmDeleteTree': _('Delete "%(label)s" and its %(count)s sub-items?'),
            'actions': {
                'addChild': _('Add child'), 'moveUp': _('Move up'), 'moveDown': _('Move down'),
                'indent': _('Indent'), 'outdent': _('Outdent'), 'delete': _('Delete'),
                'more': _('More actions'), 'expand': _('Expand'), 'collapse': _('Collapse'),
            },
        }
        return ctx


class MenuTreeView(StaffRequiredMixin, View):
    def get(self, request, menu_id):
        return JsonResponse(services.serialize_tree(get_object_or_404(Menu, pk=menu_id)))


class ItemCreateView(JsonApiView):
    def handle(self, request, data, menu_id):
        item = services.create_item(menu_id, data.get('version'), data, request.user,
                                    parent_id=optional_id(data.get('parent_id')))
        return {'item': {'id': item.pk}}


class ItemUpdateView(JsonApiView):
    def handle(self, request, data, menu_id, item_id):
        item = services.update_item(menu_id, item_id, data.get('version'), data, request.user)
        return {'item': {'id': item.pk}}


class ItemMoveView(JsonApiView):
    def handle(self, request, data, menu_id, item_id):
        item = services.move_item(menu_id, item_id, data.get('version'), optional_id(data.get('target_id')),
                                  data.get('position'), request.user)
        return {'item': {'id': item.pk}}


class ItemDeleteView(JsonApiView):
    def handle(self, request, data, menu_id, item_id):
        return {'deleted': services.delete_item(menu_id, item_id, data.get('version'), request.user)}



class ItemImageView(StaffRequiredMixin, View):
    """Multipart upload (field `image`) or removal (`remove=1`) of an item's image. Needs `version`."""
    http_method_names = ['post']

    def post(self, request, menu_id, item_id):
        image = request.FILES.get('image')
        if image is None and request.POST.get('remove') != '1':
            return error_response(_('Choose an image to upload.'), 400)
        try:
            services.set_item_image(menu_id, item_id, request.POST.get('version'), image, request.user)
        except services.InvalidData as error:
            return JsonResponse({'errors': error.errors}, status=400)
        except services.StaleMenuError:
            return error_response(_('This menu was changed by someone else; it has been reloaded.'), 409)
        except (Menu.DoesNotExist, MenuItem.DoesNotExist):
            raise Http404
        return JsonResponse({'item': {'id': item_id}})

class LinkTargetsView(StaffRequiredMixin, View):
    """Search for the editor's pickers, in select2's format. Public objects of this store only."""

    def get(self, request):
        kind = request.GET.get('type')
        query = request.GET.get('q', '').strip()[:100]
        if kind == MenuItem.LINK_CATEGORY:
            objects = Category.objects.filter(is_public=True, name__icontains=query).order_by('path')
            results = [{'id': c.pk, 'text': c.full_name} for c in objects[:SEARCH_LIMIT]]
        elif kind == MenuItem.LINK_PRODUCT:
            objects = (Product.objects.filter(is_public=True, title__icontains=query)
                       .exclude(structure=Product.CHILD).order_by('title'))
            results = [{'id': p.pk, 'text': p.get_title()} for p in objects[:SEARCH_LIMIT]]
        elif kind == MenuItem.LINK_PAGE:
            objects = FlatPage.objects.filter(title__icontains=query).order_by('title')
            results = [{'id': p.pk, 'text': p.title} for p in objects[:SEARCH_LIMIT]]
        else:
            return JsonResponse({'errors': {'type': [_('Unknown link type.')]}}, status=400)
        return JsonResponse({'results': results})


@method_decorator(xframe_options_sameorigin, name='dispatch')
class MenuPreviewView(StaffRequiredMixin, DetailView):
    template_name = 'oscar/dashboard/configurable_menu/menu_preview.html'
    model = Menu
    pk_url_kwarg = 'menu_id'
    context_object_name = 'menu'

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['menu_items'] = services.build_nav_tree(self.object)
        return ctx


def legacy_redirect(request, menu_id=None, rest=None):
    """Old /dashboard/partner-configurable-menu/... URLs. The targets are permission-protected."""
    if menu_id is None:
        return redirect('dashboard:configurable_menu:menu-list', permanent=True)
    return redirect('dashboard:configurable_menu:menu-editor', menu_id=menu_id, permanent=True)

"""Reads and writes for navigation menus. Views stay thin; every rule lives here.

All item lookups are scoped to the menu given by the caller. Item mutations lock the menu row,
check the editor's version (409 on mismatch) and bump it.
"""
import logging

from django import forms
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.models import Max
from django.utils.translation import gettext as _, gettext_lazy
from oscar.core.loading import get_model

from apps.dashboard.configurable_menu.forms import MenuForm, MenuItemDataForm
from apps.dashboard.ajax import ActionError, ConflictError, InvalidData, form_errors  # noqa: F401 (InvalidData is re-exported)

Menu = get_model('configurable_menu', 'PartnerConfigurableMenu')
MenuItem = get_model('configurable_menu', 'PartnerConfigurableMenuItem')

audit_logger = logging.getLogger('primzel.audit')

MAX_IMAGE_BYTES = 5 * 1024 * 1024

TREEBEARD_POSITIONS = {'before': 'left', 'after': 'right', 'first-child': 'first-child', 'last-child': 'last-child'}


class MoveError(ActionError):
    pass


class StaleMenuError(ConflictError):
    message = gettext_lazy('This menu was changed by someone else; it has been reloaded.')


def audit(action, user, menu_id, item_id=None):
    # Ids only: no labels, URLs or other content in logs.
    audit_logger.info('menu_audit action=%s menu_id=%s item_id=%s user_id=%s schema=%s', action, menu_id,
                      item_id if item_id is not None else '-', getattr(user, 'pk', None), connection.schema_name)


_form_errors = form_errors


def _require_staff(user):
    """Data-layer authorisation, in addition to the views': allow active staff only, deny everything else."""
    if user is None or not (user.is_authenticated and user.is_active and user.is_staff):
        raise PermissionDenied


def _audit_on_commit(action, user, menu_id, item_id=None):
    """Audit inside a transaction: the line is written only if the change commits."""
    transaction.on_commit(lambda: audit(action, user, menu_id, item_id))


def _lock_menu(menu_id, version):
    menu = Menu.objects.select_for_update().get(pk=menu_id)
    if version is None or version != menu.version:
        raise StaleMenuError()
    return menu


def _get_item(menu, item_id):
    return MenuItem.objects.get(pk=item_id, patner_menu=menu)


def _menu_items(menu):
    return (MenuItem.objects.filter(patner_menu=menu).order_by('path')
            .select_related('link_category', 'link_product', 'link_page'))


def _subtree_height(item):
    deepest = item.get_descendants().aggregate(deepest=Max('depth'))['deepest']
    return deepest - item.depth if deepest else 0


def _attach(roots, stack, depth, node):
    """Append node under the closest shallower node on the stack (items arrive in path order)."""
    while stack and stack[-1][0] >= depth:
        stack.pop()
    (stack[-1][1]['children'] if stack else roots).append(node)
    stack.append((depth, node))


def serialize_tree(menu):
    roots, stack = [], []
    for item in _menu_items(menu):
        url = item.get_link_url()
        target = item.get_link_target()
        _attach(roots, stack, item.depth, {
            'id': item.pk,
            'label': item.name,
            'link_type': item.link_type,
            'target_id': target.pk if target is not None and item.link_type != MenuItem.LINK_URL else None,
            'target_label': item.get_target_label(),
            'link_url': item.link_url,
            'url': url,
            'visible': item.is_public,
            'new_tab': item.open_in_new_tab,
            'image_url': item.image.url if item.image else None,
            'broken': url is None,
            'children': [],
        })
    return {'version': menu.version, 'items': roots}


def build_nav_tree(menu):
    """What customers see: visible items with a working link, minus subtrees of skipped items.

    Nodes: {label, url, new_tab, image, children}.
    """
    roots, stack, skip_below = [], [], None
    for item in _menu_items(menu):
        if skip_below is not None and item.depth > skip_below:
            continue
        skip_below = None
        url = item.get_link_url()
        if not item.is_public or url is None:
            skip_below = item.depth
            continue
        _attach(roots, stack, item.depth, {
            'label': item.name, 'url': url, 'new_tab': item.open_in_new_tab, 'children': [],
            # Storage name (a plain string, so the tree caches cleanly); used by the eggs mega-menu.
            'image': item.image.name if item.image else None,
        })
    return roots


def build_footer_tree(menu):
    """The storefront footer's links. Top-level items with visible children become columns (heading and links);
    top-level items without them go in the bottom link row. Levels below the second are not shown."""
    columns, links = [], []
    for node in build_nav_tree(menu):
        if node['children']:
            columns.append(dict(node, children=[dict(child, children=[]) for child in node['children']]))
        else:
            links.append(node)
    return {'columns': columns, 'links': links}


def create_menu(data, user):
    _require_staff(user)
    form = MenuForm({'title': data.get('title', '')})
    if not form.is_valid():
        raise InvalidData(_form_errors(form))
    menu = form.save()
    audit('menu_created', user, menu.pk)
    return menu


def update_menu(menu_id, data, user):
    _require_staff(user)
    try:
        return _update_menu(menu_id, data, user)
    except IntegrityError:
        # Another request set the footer or primary menu at the same moment (single-footer/primary constraints).
        raise StaleMenuError()


def _update_menu(menu_id, data, user):
    with transaction.atomic():
        menu = Menu.objects.select_for_update().get(pk=menu_id)
        # Refuse before any write or audit line, so a rolled-back request leaves no audit trail.
        if data.get('make_primary') is True and not menu.is_primary and menu.is_footer:
            raise ActionError(_('This menu is the footer menu. Remove it from the footer first.'))
        if 'make_footer' in data:
            if not isinstance(data['make_footer'], bool):
                raise InvalidData({'make_footer': [_('Send true or false.')]})
            asks_primary = data.get('make_primary') is True and not menu.is_primary
            if data['make_footer'] is True and not menu.is_footer and (menu.is_primary or asks_primary):
                raise ActionError(_('The primary menu cannot also be the footer menu.'))
        if 'title' in data:
            form = MenuForm({'title': data.get('title') or ''}, instance=menu)
            if not form.is_valid():
                raise InvalidData(_form_errors(form))
            form.save()
            _audit_on_commit('menu_renamed', user, menu.pk)
        if data.get('make_primary') is True and not menu.is_primary:
            menu.make_primary()
            _audit_on_commit('menu_set_primary', user, menu.pk)
        if 'make_footer' in data:
            make_footer = data['make_footer']
            if make_footer and not menu.is_footer:
                menu.make_footer()
                _audit_on_commit('menu_set_footer', user, menu.pk)
            elif not make_footer and menu.is_footer:
                menu.is_footer = False
                menu.save(update_fields=['is_footer', 'updated_at'])
                _audit_on_commit('menu_unset_footer', user, menu.pk)
    return menu


def delete_menu(menu_id, user):
    _require_staff(user)
    with transaction.atomic():
        menu = Menu.objects.select_for_update().get(pk=menu_id)
        count = MenuItem.objects.filter(patner_menu=menu).count()
        menu.delete()
    audit('menu_deleted', user, menu_id)
    return count


def create_item(menu_id, version, data, user, parent_id=None):
    _require_staff(user)
    with transaction.atomic():
        menu = _lock_menu(menu_id, version)
        parent = _get_item(menu, parent_id) if parent_id is not None else None
        if parent is not None and parent.depth >= MenuItem.MAX_DEPTH:
            raise MoveError(_('Menus can have at most %d levels.') % MenuItem.MAX_DEPTH)
        form = MenuItemDataForm(data)
        if not form.is_valid():
            raise InvalidData(_form_errors(form))
        instance = form.save(commit=False)
        instance.patner_menu = menu
        item = parent.add_child(instance=instance) if parent is not None else MenuItem.add_root(instance=instance)
        menu.touch()
    audit('item_created', user, menu_id, item.pk)
    return item


def update_item(menu_id, item_id, version, data, user):
    _require_staff(user)
    with transaction.atomic():
        menu = _lock_menu(menu_id, version)
        item = _get_item(menu, item_id)
        form = MenuItemDataForm(data, instance=item)
        if not form.is_valid():
            raise InvalidData(_form_errors(form))
        item = form.save()
        menu.touch()
    audit('item_updated', user, menu_id, item.pk)
    return item


def move_item(menu_id, item_id, version, target_id, position, user):
    _require_staff(user)
    with transaction.atomic():
        menu = _lock_menu(menu_id, version)
        item = _get_item(menu, item_id)
        if target_id is None:
            # End of the top level: after this menu's last root.
            roots = list(MenuItem.get_root_nodes().filter(patner_menu=menu).exclude(pk=item.pk))
            if not roots:
                return item
            target, treebeard_position = roots[-1], 'right'
        else:
            if position not in TREEBEARD_POSITIONS:
                raise MoveError(_('Unknown position.'))
            target = MenuItem.objects.filter(pk=target_id, patner_menu=menu).first()
            if target is None:
                raise MoveError(_('The target item is not in this menu.'))
            treebeard_position = TREEBEARD_POSITIONS[position]
        if target.pk == item.pk or target.is_descendant_of(item):
            raise MoveError(_("An item can't be moved into itself."))
        as_child = treebeard_position in ('first-child', 'last-child')
        new_depth = target.depth + 1 if as_child else target.depth
        if new_depth + _subtree_height(item) > MenuItem.MAX_DEPTH:
            raise MoveError(_('Menus can have at most %d levels.') % MenuItem.MAX_DEPTH)
        item.move(target, treebeard_position)
        menu.touch()
    audit('item_moved', user, menu_id, item_id)
    return _get_item(menu, item_id)


def delete_item(menu_id, item_id, version, user):
    _require_staff(user)
    with transaction.atomic():
        menu = _lock_menu(menu_id, version)
        item = _get_item(menu, item_id)
        count = item.get_descendant_count() + 1
        item.delete()
        menu.touch()
    audit('item_deleted', user, menu_id, item_id)
    return count


def set_item_image(menu_id, item_id, version, image, user):
    """Replace an item's image with an uploaded file, or remove it when `image` is None."""
    _require_staff(user)
    with transaction.atomic():
        menu = _lock_menu(menu_id, version)
        item = _get_item(menu, item_id)
        if image is not None:
            if image.size > MAX_IMAGE_BYTES:
                raise InvalidData({'image': [_('Images must be 5 MB or smaller.')]})
            try:
                forms.ImageField().clean(image)  # Pillow check; rewinds the file afterwards
            except ValidationError as error:
                raise InvalidData({'image': error.messages})
            item.image = image
            item.save(update_fields=['image'])
            action = 'item_image_updated'
        else:
            item.image = None
            item.save(update_fields=['image'])
            action = 'item_image_removed'
        menu.touch()
    audit(action, user, menu_id, item_id)
    return item

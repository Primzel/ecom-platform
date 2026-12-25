"""Render-time guard for store-tier templates. Store templates are untrusted: they see a reduced context, and every
variable lookup refuses private names, dangerous attributes and anything in the public (shared) schema.

See "Template and JS safety -> Threat 1" in docs/superpowers/specs/2026-12-24-store-uploaded-themes-design.md.
Platform and partner templates never pass through here. Template tags still receive real objects: they are platform
code. Everything here is module-level and adds no database queries.
"""
import contextvars
import datetime
import inspect
import logging
import uuid
from collections.abc import Mapping, MappingView, Sequence
from decimal import Decimal
from types import ModuleType

from django.conf import LazySettings, Settings, settings
from django.core.signals import setting_changed
from django.dispatch import receiver
from django.core.paginator import Page
from django.db import models
from django.http import HttpRequest
from django.db.models.manager import BaseManager
from django.db.models.query import ModelIterable, RawQuerySet
from django.template.base import (
    DebugLexer, FilterExpression, Lexer, Node, NodeList, Origin, Parser, Template, Token, Variable,
    VariableDoesNotExist, VariableNode, render_value_in_context,
)
from django.template.base import logger as django_logger
from django.template.backends.base import BaseEngine
from django.template.context import BaseContext, ContextDict
from django.template import defaultfilters
from django.template.base import TokenType
from django.template.defaulttags import CycleNode, DebugNode, FirstOfNode, URLNode
from django.template.engine import Engine
from django.template.exceptions import TemplateSyntaxError
from django.template.library import Library, TagHelperNode
from django.template.loader_tags import BlockNode
from django.template.loaders.base import Loader
from django.templatetags.i18n import BlockTranslateNode, TranslateNode
from django.utils.functional import LazyObject, Promise, SimpleLazyObject, empty
from django.utils.html import conditional_escape
from django.utils.safestring import SafeData, SafeString, mark_safe
from django.utils.timezone import template_localtime

logger = logging.getLogger('primzel.themes')

# The brief's names, plus request.environ (the WSGI environ: under runserver it copies os.environ, secrets included),
# request.headers (Cookie, Authorization), the user's session auth hashes (derived from the password hash) and
# PaymentMethod's encrypted secret_key / signing_secret_key (decrypted on access; `payment_methods` is an allowed root),
# and request input (GET, POST, FILES, paths; `body` only on a request: see is_request_body): a store template must not reflect what the shopper sent.
DENIED_NAMES = frozenset({'objects', 'tenant', 'schema_name', 'session', 'META', 'COOKIES', 'password',
                          'site', 'domain_url', 'domains',
                          'environ', 'headers', 'get_session_auth_hash', 'get_session_auth_fallback_hash',
                          'secret_key', 'signing_secret_key',
                          'GET', 'POST', 'FILES', 'resolver_match', 'get_full_path', 'build_absolute_uri', 'path_info',
                          'values', 'values_list', 'query', 'raw', 'extra', 'iterator', 'in_bulk', 'user_set',
                          # The CSP nonce (request.csp_nonce; `nonce` in the integrations templates' context) is for
                          # platform scripts only: a store template that could print it could nonce its own markup.
                          'csp_nonce', 'nonce'})

# Template machinery, settings and modules a lookup may never step into: {{ block.context.dicts }} would reach the
# unreduced context, {{ form.renderer.engine.engine }} the template engine.
_INTERNAL_TYPES = (BaseContext, Node, NodeList, Template, Origin, Engine, BaseEngine, Loader, Library, Parser,
                   LazySettings, Settings, ModuleType)
# After a QuerySet or Manager (related managers included) only these lookups, or an integer index, are allowed.
# values()/values_list() would drop .defer() and decrypt secrets, and return dicts the name rules can't see.
QUERYSET_ALLOWED_LOOKUPS = frozenset({'all', 'count', 'exists', 'first', 'last'})
_QUERYSET_TYPES = (models.QuerySet, BaseManager, RawQuerySet)

# After an auth user instance (or AnonymousUser) only these lookups are allowed. The shopper rendering the page (same
# pk as the request's user) may also read USER_SELF_LOOKUPS. Everything else (groups, addresses, orders, is_staff,
# last_login, reverse relations, …) is refused: a store template sees only the shopper's own basic details.
USER_ANY_LOOKUPS = frozenset({'is_authenticated', 'is_anonymous', 'first_name', 'get_short_name'})
USER_SELF_LOOKUPS = frozenset({'last_name', 'email', 'get_full_name', 'username'})
# The shopper: the user of the real request (Context.request, set by RequestContext; templates can't write it), lazy
# and not forced. No real request (plain Context: emails, Celery) means no shopper. Kept on the Context object.
REQUEST_USER_ATTR = 'primzel_store_request_user'
# Identity of the trusted personal-data roots (user, order, basket) as the outermost store render received them.
TRUSTED_ROOTS_ATTR = 'primzel_store_trusted_roots'

# Personal-data field names. Allowed only when the lookup's root is the shopper's own object (PERSONAL_DATA_ROOTS,
# by identity with what the outermost store render received; `request` only if it is the real request), on a Django
# form (field access) or, for `name`, on catalogue/checkout display objects (_name_types). Refused anywhere else,
# including names a template binds itself ({% for r in … %}, {% with o=order %}), with two exceptions decided by the
# object, never the name: a shopper-owned row (_owned_types) that belongs to the shopper, and a model instance this
# render already reached on a trusted path (TRUSTED_OBJECTS_ATTR). Untrusted model instances may only follow
# MODEL_TRAVERSAL, and only printable values (_printable) ever become text.
PERSONAL_DATA_FIELDS = frozenset({'email', 'guest_email', 'phone_number', 'phone', 'mobile', 'name',
                                  'line1', 'line2', 'line3', 'line4', 'postcode', 'state'})
PERSONAL_DATA_ROOTS = frozenset({'user', 'request', 'order', 'basket'})
# Trust is per step: the current object is trusted only if it is a trusted root, or was reached from a trusted object
# by one of these attribute steps (request.user, request.basket, basket.owner, order.user, *.shipping_address,
# *.billing_address). Any other step (lines, a manager, queryset, index) drops trust for the rest of the chain, as does
# reaching a catalogue model or a review. An Oscar address may be read only while trusted.
OWNED_ATTRIBUTES = frozenset({'user', 'basket', 'owner', 'shipping_address', 'billing_address'})
_type_cache = {}

# Shopper-owned rows (_owned_types): trusted exactly when the row itself says it belongs to this render's shopper,
# checked on the item at every step that reaches one and again when it is printed, however it was reached
# (`{% for address in addresses %}`, an index, `.first`, `|first`, a crafted list). A row that fails is refused like an
# untrusted address: every lookup on it, and printing it, renders ''. No shopper (no real request, anonymous) owns
# no user-owned row.
#   UserAddress: user_id == shopper pk.            WishList: owner_id == shopper pk.
#   Basket: pk of the trusted `basket` root or of an already loaded request.basket, or owner_id == shopper pk.
#   basket Line: basket_id is one of those baskets. Order: pk of the trusted `order` root, or user_id == shopper pk.
#   order Line: order_id is the trusted `order` root.
# Model instances the guard itself reached on a trusted path (order.shipping_address, request.user) are remembered by
# identity for the rest of the outermost store render, so `{% with address=order.shipping_address %}` keeps its trust
# and the address may be printed. Never by name: a rebound name holding another object is not in the registry.
# Bounded; when full, nothing more is trusted.
TRUSTED_OBJECTS_ATTR = 'primzel_store_trusted_objects'
TRUSTED_OBJECTS_MAX = 1000

# Traversal allow-list for model instances that are NOT trusted (not on the shopper's own path, not a shopper-owned
# row). Deny by default: a model class not listed here refuses every lookup (Order, Basket, basket/order Line,
# PaymentEvent, VoucherApplication, ProductAlert, UserProductView, WishList lines, …), and a listed class refuses every
# name not listed, which includes every reverse relation (`line_set`, `basket_lines`, `includes`, `excludes`,
# `useraddress_set`, `stockrecords.*.line_set`, `wishlists_lines`, `alerts`, …). First matching class wins
# (isinstance); the class -> entry map is cached, so the check is one dict lookup. Users follow USER_*_LOOKUPS instead;
# addresses and shopper-owned rows are refused whole when untrusted. Each entry: (app_label, model), names, predicate
# (optional: the instance must also pass it). Start from what the eggs and fixture store themes use.
MODEL_TRAVERSAL = (
    # Public catalogue data, as Oscar's own product pages show it. No reverse relation except the catalogue's own
    # display relations (children, images, attribute values, approved-review manager, stock records, recommendations).
    (('catalogue', 'Product'), frozenset({
        'id', 'pk', 'title', 'slug', 'description', 'structure', 'is_public', 'is_discountable', 'get_is_discountable',
        'get_title', 'get_absolute_url', 'get_product_class', 'product_class', 'is_parent', 'is_child',
        'is_standalone', 'parent', 'children', 'has_options', 'options', 'rating', 'num_approved_reviews', 'reviews',
        'primary_image', 'get_all_images', 'images', 'get_missing_image', 'attribute_values', 'attribute_summary',
        'categories', 'get_categories', 'recommended_products', 'stockrecords', 'date_created', 'date_updated',
        'meta_title', 'meta_description', 'get_meta_title', 'get_meta_description'}), None),
    (('catalogue', 'Category'), frozenset({
        'id', 'pk', 'name', 'slug', 'description', 'full_name', 'get_absolute_url', 'image', 'depth', 'is_public',
        'get_children', 'get_descendants', 'get_descendants_and_self', 'get_ancestors', 'get_ancestors_and_self',
        'get_parent', 'has_children', 'meta_title', 'meta_description', 'get_meta_title', 'get_meta_description'}),
     None),
    (('catalogue', 'ProductClass'), frozenset({'id', 'pk', 'name', 'slug', 'requires_shipping', 'track_stock'}), None),
    (('catalogue', 'ProductAttribute'), frozenset({'id', 'pk', 'name', 'code', 'type', 'required'}), None),
    # Not value_entity / value_option(s) / value_file etc. directly. `value` can still be an entity (a generic FK to any
    # model): such a value is an untrusted instance of its own class, so this table and _printable apply to it.
    (('catalogue', 'ProductAttributeValue'), frozenset({'id', 'pk', 'attribute', 'value', 'value_as_text',
                                                        'value_as_html'}), None),
    (('catalogue', 'AttributeOption'), frozenset({'id', 'pk', 'option'}), None),
    (('catalogue', 'Option'), frozenset({'id', 'pk', 'name', 'code', 'type', 'required', 'is_required'}), None),
    (('catalogue', 'ProductImage'), frozenset({'id', 'pk', 'original', 'caption', 'display_order', 'is_primary',
                                               'product'}), None),
    # Selling price and SKU only: no cost price, stock levels, allocations or order/basket lines.
    (('partner', 'StockRecord'), frozenset({'id', 'pk', 'partner', 'partner_sku', 'price', 'price_currency',
                                            'product'}), None),
    (('partner', 'Partner'), frozenset({'id', 'pk', 'name', 'code', 'display_name', 'image'}), None),
    # Approved reviews only (any other review refuses every lookup); never the reviewing user or their email.
    # reviewer_name is the public attribution Oscar's own product page prints.
    (('reviews', 'ProductReview'), frozenset({
        'id', 'pk', 'title', 'body', 'score', 'date_created', 'reviewer_name', 'num_up_votes', 'num_down_votes',
        'delta_votes', 'product', 'get_absolute_url'}), 'approved'),
    (('address', 'Country'), frozenset({'pk', 'iso_3166_1_a2', 'iso_3166_1_a3', 'iso_3166_1_numeric', 'code', 'name',
                                        'printable_name', 'is_shipping_country', 'display_order'}), None),
    # Store-defined promotions: titles and dates. A voucher's code, offers and applications are never reachable.
    (('offer', 'ConditionalOffer'), frozenset({'id', 'pk', 'name', 'slug', 'description', 'get_absolute_url',
                                               'offer_type', 'start_datetime', 'end_datetime'}), None),
    (('voucher', 'Voucher'), frozenset({'id', 'pk', 'name', 'start_datetime', 'end_datetime'}), None),
    (('offer', 'Range'), frozenset({'id', 'pk', 'name', 'slug', 'description', 'get_absolute_url', 'is_public'}), None),
    (('flatpages', 'FlatPage'), frozenset({'id', 'pk', 'url', 'title', 'content'}), None),
    # The store's own public settings (the store's contact details, not a customer's).
    (('settings', 'Setting'), frozenset({'pk', 'store_name', 'tagline', 'logo', 'logo_size', 'store_from_email',
                                         'store_phone_number'}), None),
)

# Printable values: what `{{ }}`, a text-producing filter or a printing tag (firstof, cycle, trans, blocktrans) may turn
# into text. Anything else renders '' (its __str__ could print another customer's data: an address, an order, a basket
# owner's username). Containers (list, tuple, dict, set) print only if every member does. Display models below have a
# __str__ that prints catalogue/store display data only (name, title, option, printable_name, store_name, url+title).
_PRIMITIVE_TYPES = (str, int, float, Decimal, datetime.date, datetime.time, datetime.timedelta, uuid.UUID, range,
                    Promise, type(None))
PRINTABLE_MODELS = (('catalogue', 'Product'), ('catalogue', 'Category'), ('catalogue', 'ProductClass'),
                    ('catalogue', 'AttributeOption'), ('partner', 'Partner'), ('address', 'Country'),
                    ('offer', 'ConditionalOffer'), ('voucher', 'Voucher'), ('flatpages', 'FlatPage'),
                    ('settings', 'Setting'))

# Filters that pass values through or only count/test them, never calling str() on them: they may take any value (the
# result is checked where it is printed). Every other filter (join, stringformat, add, slugify, safe, …, and every
# library filter) may only take printable values and arguments.
# |dictsort / |dictsortreversed read their key off every item: only a single name (no dots, not denied) that each
# item allows (MODEL_TRAVERSAL for model rows; any key for dicts). Anything else renders ''.
DICTSORT_FILTERS = frozenset({defaultfilters.dictsort, defaultfilters.dictsortreversed})

# Built-in tags a store template can't use at all (refused at compile time). {% querystring %} (Django 5.1+) reflects
# request.GET into the page and prints its values without the printable check. ({% debug %} is refused separately.)
STORE_REFUSED_BUILTIN_TAGS = frozenset({'querystring'})

STRUCTURAL_FILTERS = frozenset({defaultfilters.first, defaultfilters.last, defaultfilters.slice_filter,
                                defaultfilters.random, defaultfilters.length, defaultfilters.default,
                                defaultfilters.default_if_none, defaultfilters.yesno, defaultfilters.pluralize})

# What a store template sees of `payment_methods`: a projection, never PaymentMethod objects (their encrypted
# secret_key / signing_secret_key decrypt on access). Plus payment_gateway as {'slug': …} for the gateway partials.
PAYMENT_METHOD_FIELDS = ('id', 'title', 'charges', 'price_currency', 'currency_factory', 'publishable_key')

# Container walk for shared objects: depth and element budget per check. Exceeding either fails closed (refused).
_HOLDS_SHARED_DEPTH = 6
_HOLDS_SHARED_BUDGET = 10000
_NOT_CONTAINERS = (str, bytes, bytearray, range, memoryview)

# Refusals are logged once per (template, variable, part). Bounded so a hostile theme can't grow it without limit.
_logged = set()
_LOGGED_MAX = 10000
# The store template being rendered, kept on the Context object (not in it, so templates can't read it) for logs.
STORE_TEMPLATE_ATTR = 'primzel_store_template'


def is_denied_name(part):
    return part.startswith('_') or part in DENIED_NAMES


def is_request_body(current, bit, index, root):
    """`body` is refused on a request only: it is a common field name on models (an article's body is fine)."""
    return bit == 'body' and index > 0 and (isinstance(current, HttpRequest) or (index == 1 and root == 'request'))


def touches_shared_schema(value):
    """True for a model instance, model class, queryset or manager of an app that lives only in the public schema."""
    labels = settings.THEME_SHARED_ONLY_APP_LABELS
    if isinstance(value, models.Model):
        return value._meta.app_label in labels
    if isinstance(value, (models.QuerySet, BaseManager, RawQuerySet)):
        model = getattr(value, 'model', None)
        return model is not None and model._meta.app_label in labels
    if isinstance(value, type) and issubclass(value, models.Model):
        return value._meta.app_label in labels
    return False


def _unsafe_queryset(value):
    """A RawQuerySet, or a QuerySet that yields something other than model instances (values, values_list)."""
    if isinstance(value, RawQuerySet):
        return True
    return isinstance(value, models.QuerySet) and value._iterable_class is not ModelIterable


def _user_types():
    """(User model, AnonymousUser), resolved once per process."""
    types = _type_cache.get('user')
    if types is None:
        from django.contrib.auth import get_user_model
        from django.contrib.auth.models import AnonymousUser
        types = _type_cache['user'] = (get_user_model(), AnonymousUser)
    return types


def _name_types():
    """Objects whose `name` is display data, not personal data: catalogue models, form fields, shipping methods and
    surcharges. Resolved once per process."""
    types = _type_cache.get('name')
    if types is None:
        from django.forms.boundfield import BoundField
        from oscar.core.loading import get_class, get_model
        types = _type_cache['name'] = (
            get_model('catalogue', 'Product'), get_model('catalogue', 'Category'),
            get_model('catalogue', 'ProductClass'), get_model('catalogue', 'Option'),
            get_model('catalogue', 'ProductAttribute'), get_model('partner', 'Partner'),
            get_model('offer', 'Range'), BoundField,
            get_class('shipping.methods', 'Base'), get_class('checkout.surcharges', 'BaseSurcharge'),
            # Store-defined offer and voucher titles, and country names: never customer data. (A WishList's name is
            # the customer's own text: it renders only from the shopper's own list, see _owned_types.)
            get_model('offer', 'ConditionalOffer'), get_model('voucher', 'Voucher'), get_model('address', 'Country'),
        )
    return types


def _untrusted_types():
    """Objects that end trust: catalogue models and reviews. Resolved once per process."""
    types = _type_cache.get('untrusted')
    if types is None:
        from oscar.core.loading import get_model
        types = _type_cache['untrusted'] = (
            get_model('catalogue', 'Product'), get_model('catalogue', 'Category'),
            get_model('catalogue', 'ProductClass'), get_model('catalogue', 'Option'),
            get_model('catalogue', 'ProductAttribute'), get_model('partner', 'Partner'),
            get_model('offer', 'Range'), get_model('reviews', 'ProductReview'),
        )
    return types


def _loaded(value):
    """`value`, or None if it is a LazyObject not evaluated yet (checking it must not run its query)."""
    if isinstance(value, LazyObject) and value._wrapped is empty:
        return None
    return value


def _root_pk(context, name):
    roots = getattr(context, TRUSTED_ROOTS_ATTR, None) or {}
    value = _loaded(roots.get(name))
    return value.pk if isinstance(value, models.Model) else None


def _trusted_basket_pks(context):
    pks = {_root_pk(context, 'basket')}
    request = getattr(context, 'request', None)
    basket = _loaded(getattr(request, 'basket', None)) if request is not None else None
    if isinstance(basket, models.Model):
        pks.add(basket.pk)
    pks.discard(None)
    return pks


def _user_owned(column):
    def check(context, value):
        pk = _shopper_pk(context)
        return pk is not None and getattr(value, column, None) == pk
    return check


def _shopper_basket(context, value):
    return (value.pk is not None and value.pk in _trusted_basket_pks(context)) or _user_owned('owner_id')(context, value)


def _shopper_basket_line(context, value):
    return value.basket_id is not None and value.basket_id in _trusted_basket_pks(context)


def _shopper_order(context, value):
    return (value.pk is not None and value.pk == _root_pk(context, 'order')) or _user_owned('user_id')(context, value)


def _shopper_order_line(context, value):
    return value.order_id is not None and value.order_id == _root_pk(context, 'order')


def _owned_types():
    """(model, owner check) for shopper-owned rows. Resolved once per process."""
    types = _type_cache.get('owned')
    if types is None:
        from oscar.core.loading import get_model
        types = _type_cache['owned'] = (
            (get_model('address', 'UserAddress'), _user_owned('user_id')),
            (get_model('wishlists', 'WishList'), _user_owned('owner_id')),
            (get_model('basket', 'Basket'), _shopper_basket),
            (get_model('basket', 'Line'), _shopper_basket_line),
            (get_model('order', 'Order'), _shopper_order),
            (get_model('order', 'Line'), _shopper_order_line),
        )
    return types


# Per-class caches (_FACTS, _SHARED_CLASSES, _USER_CLASSES, _PRINTABLE_CLASSES, _TAG_ARGUMENT_CLASSES, _PRINTS_BY_CLASS,
# _WALK_CLASSES) assume a class is not changed after its first use: a `__getattribute__` or `__class__` assigned to a
# class at runtime, or a new base patched in, would not be seen until restart. Acceptable because only platform code can
# do that (a store template cannot define, assign to or patch a class); platform code must not monkey-patch model or
# value classes at runtime.
# Per-class facts for the lookup checks: (internal, model, address, user, queryset, owner check, reflected kind,
# untrusted). Computed once per class with issubclass, in the order of the per-object checks; an object whose class
# overrides __class__ (LazyObject, mocks) gets them computed per object with isinstance instead.
_F_INTERNAL, _F_MODEL, _F_ADDRESS, _F_USER, _F_QUERYSET, _F_OWNED, _F_REFLECTED, _F_UNTRUSTED, _F_PLAIN = range(9)
_R_FORM, _R_BOUND, _R_QUERY_DICT = 1, 2, 3
_FACTS = {}


def _reflected_types():
    types = _type_cache.get('reflected')
    if types is None:
        from django.forms import BaseForm
        from django.forms.boundfield import BoundField
        from django.http import QueryDict
        types = _type_cache['reflected'] = (BaseForm, BoundField, QueryDict)
    return types


def _compute_facts(subject, check):
    """The facts for a class (check=issubclass) or one object (check=isinstance)."""
    owned = next((owner for model, owner in _owned_types() if check(subject, model)), None)
    form, bound, query_dict = _reflected_types()
    reflected = (_R_FORM if check(subject, form) else _R_BOUND if check(subject, bound)
                 else _R_QUERY_DICT if check(subject, query_dict) else None)
    internal, model = check(subject, _INTERNAL_TYPES), check(subject, models.Model)
    # Plain: a value _blocked and _refused_value always pass, decided by its class alone (strings, numbers, dates,
    # safe strings, None...): not internal, not a model row, not a container or queryset, holding no shared data.
    plain = (check is issubclass and not internal and not model and owned is None
             and _shared_class(subject) == (_STRUCT_LEAF, False))
    return (internal, model, check(subject, _address_types()), check(subject, _user_types()),
            check(subject, _QUERYSET_TYPES), owned, reflected, check(subject, _untrusted_types()), plain)


def _facts(value):
    cls = type(value)
    facts = _FACTS.get(cls)
    if facts is None:
        if _overrides_class(cls):
            return _compute_facts(value, isinstance)
        facts = _FACTS[cls] = _compute_facts(cls, issubclass)
    return facts


def _owned_row(value):
    """The owner check of a shopper-owned row, or None if `value` is not one."""
    return _facts(value)[_F_OWNED]


def _owner_trust(context, value):
    """None if `value` is not a shopper-owned row, else whether it belongs to this render's shopper."""
    check = _owned_row(value)
    return None if check is None else bool(check(context, value))


def _review_approved(value):
    return value.status == type(value).APPROVED


_PREDICATES = {'approved': _review_approved}


def _traversal_entry(cls):
    """(names, predicate) for an untrusted instance of model class `cls`, or None (not listed: every lookup refused)."""
    cache = _type_cache.get('traversal')
    if cache is None:
        from oscar.core.loading import get_model
        table = tuple((get_model(*key), names, _PREDICATES.get(predicate)) for key, names, predicate in MODEL_TRAVERSAL)
        cache = _type_cache['traversal'] = {'table': table}
    if cls not in cache:
        cache[cls] = next(((names, predicate) for model, names, predicate in cache['table']
                           if issubclass(cls, model)), None)
    return cache[cls]


def _traversal_allowed(value, part, facts=None):
    """May `part` be looked up on `value`, which is not trusted? `facts`: _facts(value), if already known."""
    facts = facts or _facts(value)
    if facts[_F_ADDRESS]:
        return False
    if not facts[_F_MODEL] or facts[_F_USER]:
        return True  # plain objects follow the other rules; users follow USER_*_LOOKUPS
    if facts[_F_OWNED] is not None:
        return False
    entry = _traversal_entry(type(value))
    if entry is None:
        return False
    names, predicate = entry
    return part in names and (predicate is None or predicate(value))


def _refused_value(value, facts=None):
    """A model row whose own predicate fails (an unmoderated review) may not be a value at all: not a step, a loop item,
    a filter result or a condition."""
    if not (facts or _facts(value))[_F_MODEL]:
        return False
    entry = _traversal_entry(type(value))
    return entry is not None and entry[1] is not None and not entry[1](value)


def _dictsort_allowed(value, arg):
    if not isinstance(arg, str) or not arg or '.' in arg or is_denied_name(arg):
        return False
    if not isinstance(value, (list, tuple)):
        return False
    for item in value:
        if isinstance(item, dict):
            continue
        if not isinstance(item, models.Model):
            return False
        entry = _traversal_entry(type(item))
        if entry is None or arg not in entry[0] or (entry[1] is not None and not entry[1](item)):
            return False
    return True


def _printable_types():
    types = _type_cache.get('printable')
    if types is None:
        from django.contrib.messages.storage.base import Message
        from django.db.models.fields.files import FieldFile
        from django.forms import BaseForm
        from django.forms.boundfield import BoundField
        from django.forms.formsets import BaseFormSet
        from django.forms.utils import ErrorDict, ErrorList
        from oscar.core.loading import get_model
        from phonenumber_field.phonenumber import PhoneNumber
        types = _type_cache['printable'] = (
            tuple(get_model(*key) for key in PRINTABLE_MODELS),
            # Platform UI objects: they render escaped widgets, labels, errors, messages and file names. PhoneNumber
            # prints the number: reaching one needs a personal-field lookup, allowed only on a trusted path.
            (BaseForm, BaseFormSet, BoundField, ErrorList, ErrorDict, Message, FieldFile, PhoneNumber),
        )
    return types


_STR_OUTPUT_HOOKS = ('__str__', '__html__', '__format__', '__repr__')
_PLAIN_STR_CLASSES = {}


def _plain_str_class(cls):
    """A str subclass prints as its own text only if no class of its own (apart from str and Django's SafeString)
    redefines how it turns into text: `class S(str): def __html__(self): ...` would print anything. Django's
    TextChoices members are platform code and print their value."""
    answer = _PLAIN_STR_CLASSES.get(cls)
    if answer is None:
        answer = issubclass(cls, models.Choices) or not any(
            hook in vars(klass) for klass in cls.__mro__ if klass not in (str, SafeString, SafeData, object)
            for hook in _STR_OUTPUT_HOOKS)
        _PLAIN_STR_CLASSES[cls] = answer
    return answer


def _printable_leaf(context, value):
    if isinstance(value, str) and not _plain_str_class(type(value)):
        return False
    if isinstance(value, _PRIMITIVE_TYPES):
        return True
    display, platform = _printable_types()
    if isinstance(value, display) or isinstance(value, platform):
        return True
    user_types = _user_types()
    if isinstance(value, user_types):
        return isinstance(value, user_types[1]) or _is_request_user(context, value)
    owned = _owner_trust(context, value)
    if owned is not None:
        return owned
    return isinstance(value, models.Model) and _carried_trust(context, value)


def _printable(context, value):
    """May `value` be turned into text? A primitive, a display model, a platform UI object, the shopper, a shopper-owned
    row that belongs to the shopper, a model reached on the shopper's trusted path in this render; or a list, tuple,
    dict or set of those (bounded walk, as _contains; over the limits fails closed)."""
    verdict, structure = _printable_class(type(value))
    if verdict is not None and (verdict or structure == _STRUCT_LEAF):
        return verdict  # most values: decided by their class alone
    budget = [_HOLDS_SHARED_BUDGET]

    def walk(item, depth):
        verdict, structure = _printable_class(type(item))
        if verdict is None:  # decided per object (and always for a class that can lie about its class)
            if _printable_leaf(context, item):
                return True
            if isinstance(item, dict):
                structure = _STRUCT_MAP
            elif isinstance(item, (list, tuple, set, frozenset, MappingView)):
                structure = _STRUCT_ITER
            else:
                return False
        elif verdict:
            return True
        if structure == _STRUCT_MAP:
            children = [part for pair in item.items() for part in pair]
        elif structure == _STRUCT_ITER:
            children = list(item)
        else:
            return False
        if depth >= _HOLDS_SHARED_DEPTH:
            return not children
        for child in children:
            budget[0] -= 1
            if budget[0] < 0 or not walk(child, depth + 1):
                return False
        return True

    return walk(value, 0)


def _printable_class(cls):
    """(verdict, structure) of _printable_leaf for every instance of `cls`: verdict True or False, or None when the
    object decides (users, shopper-owned rows and other models depend on the render; classes with a __class__
    override); structure is _STRUCT_MAP for dicts, _STRUCT_ITER for lists, tuples, sets and MappingViews, else
    _STRUCT_LEAF. Same issubclass order as _printable_leaf."""
    answer = _PRINTABLE_CLASSES.get(cls)
    if answer is None:
        display, platform = _printable_types()
        if _overrides_class(cls):
            verdict = None
        elif issubclass(cls, str) and not _plain_str_class(cls):
            verdict = False
        elif issubclass(cls, _PRIMITIVE_TYPES) or issubclass(cls, display) or issubclass(cls, platform):
            verdict = True
        elif issubclass(cls, _user_types()) or issubclass(cls, models.Model):
            verdict = None  # the shopper, a shopper-owned row (all models) or a model reached on a trusted path
        else:
            verdict = False
        if issubclass(cls, dict):
            structure = _STRUCT_MAP
        elif issubclass(cls, (list, tuple, set, frozenset, MappingView)):
            structure = _STRUCT_ITER
        else:
            structure = _STRUCT_LEAF
        answer = _PRINTABLE_CLASSES[cls] = (verdict, structure)
    return answer


def _shopper_pk(context):
    """pk of the real request's authenticated user, or None. Forces the lazy user only when called."""
    request_user = getattr(context, REQUEST_USER_ATTR, None)
    if request_user is None or not isinstance(request_user, _user_types()[0]):
        return None
    return request_user.pk


def _carried_trust(context, value):
    registry = getattr(context, TRUSTED_OBJECTS_ATTR, None)
    return bool(registry) and registry.get(id(value)) is value


def _remember_trusted(context, value):
    registry = getattr(context, TRUSTED_OBJECTS_ATTR, None)
    if registry is not None and id(value) not in registry and len(registry) < TRUSTED_OBJECTS_MAX:
        registry[id(value)] = value  # holds a reference, so the id can't be reused during the render


def _address_types():
    types = _type_cache.get('address')
    if types is None:
        from oscar.apps.address.abstract_models import AbstractAddress
        types = _type_cache['address'] = (AbstractAddress,)
    return types


def _form_types():
    types = _type_cache.get('form')
    if types is None:
        from django.forms import BaseForm
        types = _type_cache['form'] = (BaseForm,)
    return types


FORM_REFLECTED = frozenset({'data', 'initial', 'cleaned_data'})
BOUND_FIELD_REFLECTED = frozenset({'value', 'data', 'initial'})


def _reflected_lookup(current, bit, facts=None):
    """Form data, bound field values and QueryDicts hold what the shopper sent: never readable from a store template
    (`{{ form.q }}` and `{{ field.label }}` still render: escaped widgets and labels are platform code)."""
    reflected = (facts or _facts(current))[_F_REFLECTED]
    if reflected == _R_FORM:
        return bit in FORM_REFLECTED
    if reflected == _R_BOUND:
        return bit in BOUND_FIELD_REFLECTED
    return reflected == _R_QUERY_DICT


def _still_trusted(previous_trusted, part, value, facts=None):
    """Whether the object reached by `part` from a (trusted or not) object is itself trusted."""
    if not (previous_trusted and part in OWNED_ATTRIBUTES):
        return False
    facts = facts or _facts(value)
    return not facts[_F_QUERYSET] and not facts[_F_UNTRUSTED]


def _is_trusted_root(context, name, value):
    if name == 'request':
        return value is not None and value is getattr(context, 'request', None)
    trusted = getattr(context, TRUSTED_ROOTS_ATTR, None) or {}
    return name in trusted and trusted[name] is value


def _personal_lookup_allowed(current, part, trusted):
    if trusted or isinstance(current, _form_types()):
        return True
    return part == 'name' and isinstance(current, _name_types())


def _is_request_user(context, user):
    request_user = getattr(context, REQUEST_USER_ATTR, None)
    if request_user is None or getattr(user, 'pk', None) is None:
        return False
    return isinstance(request_user, type(user)) and request_user.pk == user.pk


def _user_lookup_allowed(context, user, part):
    if part in USER_ANY_LOOKUPS:
        return True
    return part in USER_SELF_LOOKUPS and _is_request_user(context, user)


def holds_shared(value):
    """True if `value` is shared-schema data or a container holding some, at any depth up to _HOLDS_SHARED_DEPTH.
    Values and raw querysets count as unsafe too (see _unsafe_queryset).

    Inside a store render, the answer for a container (or a value decided per object) is remembered for the rest of
    that outermost render (_shared_memo), keyed by identity with a reference held, so a page that checks the same
    product list in every nested template walks it once. Outside a store render nothing is remembered."""
    structure, verdict = _shared_class(type(value))
    if structure == _STRUCT_LEAF and verdict is not None:
        return verdict  # most values: decided by their class alone
    if type(value) in _SMALL_CONTAINERS and _small_and_plain(value, 2):
        return False  # {{ forloop.counter }}: a fresh small dict of numbers on every iteration
    memo = _shared_memo.get()
    if memo is not None:
        hit = memo.get(id(value))
        if hit is not None and hit[0] is value:
            return hit[1]
    result = _contains(value, _shared_item, _shared_class)
    if memo is not None and len(memo) < _SHARED_MEMO_MAX:
        memo[id(value)] = (value, result)
    return result


_SMALL_CONTAINERS = (dict, list, tuple)  # exact types only: subclasses take the full walk
_SMALL_MAX = 16


def _small_and_plain(value, depth):
    """True if `value` (an exact dict, list or tuple of at most _SMALL_MAX entries) holds only plain values (see
    _F_PLAIN) as keys and items, or such small containers nested up to `depth` levels: the walk in holds_shared would
    answer False for it (same coverage, well within _HOLDS_SHARED_DEPTH and _HOLDS_SHARED_BUDGET). Anything else:
    False, and holds_shared walks it as usual."""
    if len(value) > _SMALL_MAX:
        return False
    items = [part for pair in value.items() for part in pair] if type(value) is dict else value
    for item in items:
        if (_FACTS.get(type(item)) or _facts(item))[_F_PLAIN]:
            continue
        if depth and type(item) in _SMALL_CONTAINERS and _small_and_plain(item, depth - 1):
            continue
        return False
    return True


# Answers of holds_shared during one outermost store render: {id(value): (value, answer)}. None outside a store render.
_shared_memo = contextvars.ContextVar('primzel_store_shared_memo', default=None)
_SHARED_MEMO_MAX = 10000
# Context names _render_guarded let through during one outermost store render: {name: value}. None outside one.
_guard_seen = contextvars.ContextVar('primzel_store_guard_seen', default=None)
_UNSEEN = object()
# The guard dicts of the store renders in progress on a Context (innermost last), as pushed by _render_guarded.
GUARDS_ATTR = 'primzel_store_guards'


class _GuardDict(ContextDict):
    """The dict a store render pushes (its refused names, as ''). Records names a tag writes into it while it is the
    top of the stack (context[name] = …), so a nested store render checks those too."""

    def __setitem__(self, key, value):
        self.dirty.add(key)
        super().__setitem__(key, value)

    def setdefault(self, key, default=None):
        self.dirty.add(key)
        return super().setdefault(key, default)

    def update(self, *args, **kwargs):
        self.dirty.update(dict(*args, **kwargs))
        super().update(*args, **kwargs)

    def __delitem__(self, key):
        self.dirty.add(key)  # a refused name deleted here would show what is below it
        super().__delitem__(key)

    def pop(self, key, *default):
        self.dirty.add(key)
        return super().pop(key, *default)

    def index_in(self, context):
        """Position of this dict on `context`'s stack (by identity), or None."""
        dicts = context.dicts
        for index in range(len(dicts) - 1, -1, -1):
            if dicts[index] is self:
                return index
        return None


def _shared_item(item):
    return touches_shared_schema(item) or _unsafe_queryset(item)


def _holds_other_user(context, value):
    """True if `value` is, or holds, a user other than the shopper rendering the page."""
    structure, verdict = _user_class(type(value))
    if structure == _STRUCT_LEAF and verdict is False:
        return False
    types = _user_types()
    return _contains(value, lambda item: isinstance(item, types) and not (
        isinstance(item, types[1]) or _is_request_user(context, item)), _user_class)


# Per-class answers for the container walks, so most elements cost one dict lookup instead of an isinstance chain
# (several of them ABC checks). Every answer depends only on the class, and is computed with issubclass in the same
# order as the per-object checks. Classes that can lie about their class (a __class__ override: LazyObject, mocks) are
# never answered by class: they always take the per-object path.
_STRUCT_SLOW, _STRUCT_LEAF, _STRUCT_MAP, _STRUCT_ITER = range(4)
_SHARED_CLASSES = {}  # class -> (structure, verdict); dropped when THEME_SHARED_ONLY_APP_LABELS is replaced
_SHARED_LABELS = [None]


@receiver(setting_changed)
def _shared_labels_changed(setting, **kwargs):
    """Answers computed from THEME_SHARED_ONLY_APP_LABELS are dropped when it changes (reading the setting on every
    lookup was a measurable part of the store render)."""
    if setting == 'THEME_SHARED_ONLY_APP_LABELS':
        _SHARED_CLASSES.clear()
        _FACTS.clear()
        _SHARED_LABELS[0] = None
_USER_CLASSES = {}  # class -> (structure, verdict)
_PRINTABLE_CLASSES = {}  # class -> (verdict, structure)


_SLOT_WRAPPER = type(object.__getattribute__)


def _overrides_class(cls):
    """True if an instance of `cls` can report another class than `cls`: a `__class__` attribute (LazyObject, mocks) or
    a Python-level `__getattribute__`, which can answer `__class__` with anything (isinstance() asks it). Such classes
    are never decided by class: every check takes the per-object path. (`__getattr__` cannot: `__class__` is always
    found first. A C type's own slot wrapper, as on Decimal, is not Python code and cannot lie.)"""
    for klass in cls.__mro__:
        if klass is object:
            continue
        attributes = vars(klass)
        if '__class__' in attributes:
            return True
        getattribute = attributes.get('__getattribute__')
        if getattribute is not None and not isinstance(getattribute, _SLOT_WRAPPER):
            return True
    return False


def _contains_structure(cls):
    """How _contains treats an instance of `cls` after its predicate: walk it per object (_STRUCT_SLOW: Page, classes,
    __class__ overrides), stop (_STRUCT_LEAF: strings, querysets, managers, plain objects), or walk its keys and values
    (_STRUCT_MAP) or its items (_STRUCT_ITER)."""
    if _overrides_class(cls) or issubclass(cls, (type, Page)):
        return _STRUCT_SLOW
    if issubclass(cls, _NOT_CONTAINERS) or issubclass(cls, _QUERYSET_TYPES):
        return _STRUCT_LEAF
    if issubclass(cls, Mapping):
        return _STRUCT_MAP
    if issubclass(cls, (MappingView, set, frozenset, Sequence)):
        return _STRUCT_ITER
    return _STRUCT_LEAF


def _shared_class(cls):
    """(structure, verdict) for holds_shared: verdict is _shared_item for every instance of `cls` (True, False) or None
    (decided per object: querysets and managers, and anything _STRUCT_SLOW)."""
    answer = _SHARED_CLASSES.get(cls)  # dropped when THEME_SHARED_ONLY_APP_LABELS changes (_shared_labels_changed)
    if answer is None:
        labels = settings.THEME_SHARED_ONLY_APP_LABELS
        if labels is not _SHARED_LABELS[0]:  # replaced without a setting_changed signal: start afresh too
            _SHARED_CLASSES.clear()
            _SHARED_LABELS[0] = labels
        structure = _contains_structure(cls)
        if structure == _STRUCT_SLOW:
            verdict = None
        elif issubclass(cls, models.Model):
            verdict = cls._meta.app_label in labels
        elif issubclass(cls, _QUERYSET_TYPES):
            verdict = None  # its model, and for a QuerySet its iterable class
        else:
            verdict = False
        answer = _SHARED_CLASSES[cls] = (structure, verdict)
    return answer


def _user_class(cls):
    """(structure, verdict) for _holds_other_user: verdict False if no instance of `cls` is a user, else None."""
    answer = _USER_CLASSES.get(cls)
    if answer is None:
        structure = _contains_structure(cls)
        verdict = None if structure == _STRUCT_SLOW or issubclass(cls, _user_types()) else False
        answer = _USER_CLASSES[cls] = (structure, verdict)
    return answer


def _contains(value, predicate, classify=None):
    """True if predicate(item) holds for `value` or anything inside it, at any depth up to _HOLDS_SHARED_DEPTH.

    Walks Mapping keys and values, MappingViews, sets, Sequences (lists, tuples, custom sequences; not strings or ranges) and a
    Page's object_list. Querysets, managers and generators are never iterated (no queries, nothing consumed): a
    queryset is judged by its model. A container nested deeper than the limit, or more than _HOLDS_SHARED_BUDGET
    elements in one check, fails closed. Cost: at most one isinstance chain per element, bounded by the budget.

    `classify(cls)`, if given, returns (structure, verdict) for a whole class (_shared_class, _user_class): verdict
    True/False answers the predicate, None defers to the object; the walk then decides most elements with one dict
    lookup. The result is the same either way.
    """
    budget = [_HOLDS_SHARED_BUDGET]

    def children_of(item, structure, depth):
        children = [part for pair in item.items() for part in pair] if structure == _STRUCT_MAP else item
        if depth >= _HOLDS_SHARED_DEPTH:
            return None, len(children) > 0
        return children, False

    def slow(item, depth):
        if predicate(item):
            return True
        if isinstance(item, Page):
            item = item.object_list
            if predicate(item):
                return True
        if isinstance(item, _NOT_CONTAINERS) or isinstance(item, _QUERYSET_TYPES):
            return False
        if isinstance(item, Mapping):
            structure = _STRUCT_MAP  # keys too: {tenant: 1}
        elif isinstance(item, (MappingView, set, frozenset, Sequence)):
            structure = _STRUCT_ITER
        else:
            return False
        return walk_children(item, structure, depth)

    def walk_children(item, structure, depth):
        children, verdict = children_of(item, structure, depth)
        if children is None:
            return verdict
        for child in children:
            budget[0] -= 1
            if budget[0] < 0 or walk(child, depth + 1):
                return True
        return False

    def walk(item, depth):
        if classify is None:
            return slow(item, depth)
        structure, verdict = classify(type(item))
        if structure == _STRUCT_SLOW:
            return slow(item, depth)
        if verdict or (verdict is None and predicate(item)):
            return True
        if structure == _STRUCT_LEAF:
            return False
        return walk_children(item, structure, depth)

    return walk(value, 0)


def _blocked(value, is_root, facts=None):
    """True if a lookup or filter may not produce `value`. `facts`: _facts(value), if already known."""
    if not is_root and (facts or _facts(value))[_F_INTERNAL]:
        return True
    # Shared objects, and containers holding them at any depth: {{ product.meta }} would render <Tenant: …> reprs and
    # |first, |last, |join would unwrap them.
    return holds_shared(value)


def _log_refusal(context, variable, part):
    key = (getattr(context, STORE_TEMPLATE_ATTR, None) or '-', variable, part)
    if key not in _logged:
        if len(_logged) >= _LOGGED_MAX:
            _logged.clear()
        _logged.add(key)
        logger.warning('store_theme_lookup_refused template=%s variable=%s part=%s', *key)
    return ''


class SafeVariable(Variable):
    """Variable whose lookups refuse denied names and any step into or out of a shared-schema object.

    Untrusted model instances follow MODEL_TRAVERSAL only (unlisted models and names, including reverse relations,
    are refused); shopper-owned rows are trusted per item (_owner_trust).

    _resolve_lookup is Django 5.2's Variable._resolve_lookup (django/template/base.py) with three checks added inside
    the one loop: a denied part is refused before it is looked up; after each step (and after each call) the current
    value is refused if it is shared-schema data or a list, tuple, set or dict directly holding some; and every step
    after the root is refused if it reaches template machinery, settings or a module (the root may be `block`). A
    refusal renders ''. Django's own alters_data / do_not_call_in_templates handling is unchanged. Re-check this copy
    when Django is upgraded.
    """

    __slots__ = ()  # Variable uses __slots__; the layout must match for the __class__ switch at compile time.

    def _resolve_lookup(self, context):
        current = context
        try:  # catch-all for silent variable failures
            trusted = False  # is `current` the shopper's own object? Recomputed at every step.
            facts = None  # _facts(current), recomputed whenever `current` changes
            root = self.lookups[0]
            for index, bit in enumerate(self.lookups):
                if bit[:1] == '_' or bit in DENIED_NAMES or (bit == 'body' and is_request_body(current, bit, index, root)):
                    return self._refuse(context, bit)
                facts = _FACTS.get(type(current)) or _facts(current)
                # (The facts decide when the helpers below can only answer "allowed": skip the call then.)
                if index and facts[_F_REFLECTED] is not None and _reflected_lookup(current, bit, facts):
                    return self._refuse(context, bit)
                if (index and not trusted and (facts[_F_ADDRESS] or facts[_F_MODEL])
                        and not _traversal_allowed(current, bit, facts)):
                    return self._refuse(context, bit)
                if index and bit in PERSONAL_DATA_FIELDS and not _personal_lookup_allowed(current, bit, trusted):
                    return self._refuse(context, bit)
                if facts[_F_QUERYSET] and not (bit in QUERYSET_ALLOWED_LOOKUPS or bit.isdigit()):
                    return self._refuse(context, bit)
                if index and facts[_F_USER] and not _user_lookup_allowed(context, current, bit):
                    return self._refuse(context, bit)
                try:  # dictionary lookup
                    if not hasattr(type(current), '__getitem__'):
                        raise TypeError
                    current = current[bit]
                except (TypeError, AttributeError, KeyError, ValueError, IndexError):
                    try:  # attribute lookup
                        # Don't return class attributes if the class is the context:
                        if isinstance(current, BaseContext) and getattr(type(current), bit):
                            raise AttributeError
                        current = getattr(current, bit)
                    except (TypeError, AttributeError):
                        # Reraise if the exception was raised by a @property
                        if not isinstance(current, BaseContext) and bit in dir(current):
                            raise
                        try:  # list-index lookup
                            current = current[int(bit)]
                        except (IndexError, ValueError, KeyError, TypeError):
                            raise VariableDoesNotExist('Failed lookup for key [%s] in %r', (bit, current))
                facts = _FACTS.get(type(current)) or _facts(current)
                if not facts[_F_PLAIN] and (_blocked(current, index == 0, facts) or _refused_value(current, facts)):
                    return self._refuse(context, bit)
                if callable(current):
                    if getattr(current, 'do_not_call_in_templates', False):
                        pass
                    elif getattr(current, 'alters_data', False):
                        current = context.template.engine.string_if_invalid
                    else:
                        try:  # method call (assuming no args required)
                            current = current()
                        except TypeError:
                            try:
                                signature = inspect.signature(current)
                            except ValueError:  # No signature found.
                                current = context.template.engine.string_if_invalid
                            else:
                                try:
                                    signature.bind()
                                except TypeError:  # Arguments *were* required.
                                    current = context.template.engine.string_if_invalid
                                else:
                                    raise
                    facts = _FACTS.get(type(current)) or _facts(current)
                    if not facts[_F_PLAIN] and (_blocked(current, False, facts) or _refused_value(current, facts)):
                        return self._refuse(context, bit)
                if index == 0:
                    trusted = ((bit in PERSONAL_DATA_ROOTS and _is_trusted_root(context, bit, current))
                               or (not facts[_F_PLAIN] and _carried_trust(context, current)))
                else:
                    trusted = _still_trusted(trusted, bit, current, facts)
                owner_check = facts[_F_OWNED]
                if owner_check is not None:  # the row itself decides, whatever the path said
                    trusted = bool(owner_check(context, current))
            if trusted and facts is not None and facts[_F_MODEL]:
                _remember_trusted(context, current)
        except Exception as e:
            template_name = getattr(context, 'template_name', None) or 'unknown'
            django_logger.debug("Exception while resolving variable '%s' in template '%s'.", bit, template_name,
                                exc_info=True)
            if getattr(e, 'silent_variable_failure', False):
                current = context.template.engine.string_if_invalid
            else:
                raise
        return current

    def _refuse(self, context, part):
        return _log_refusal(context, self.var, part)


class SafeFilterExpression(FilterExpression):
    """FilterExpression that runs the barrier after every filter (so on the final value too). The resolved variable
    itself is checked by SafeVariable.

    resolve() is Django 5.2's FilterExpression.resolve with those checks added. A blocked value stops the chain and
    renders '' (logged once per template and expression). This covers {{ }}, {% if %}, {% for %}, {% with %},
    {% include … with %} and every tag argument, so tags and included platform templates never receive a shared
    object a filter unwrapped. Re-check this copy when Django is upgraded.
    """

    __slots__ = ()  # FilterExpression uses __slots__; the layout must match for the __class__ switch.

    def resolve(self, context, ignore_failures=False):
        if self.is_var:
            try:
                obj = self.var.resolve(context)
            except VariableDoesNotExist:
                if ignore_failures:
                    obj = None
                else:
                    string_if_invalid = context.template.engine.string_if_invalid
                    if string_if_invalid:
                        if '%s' in string_if_invalid:
                            return string_if_invalid % self.var
                        else:
                            return string_if_invalid
                    else:
                        obj = string_if_invalid
        else:
            obj = self.var
        # The resolved variable was already checked for shared data by SafeVariable (every Variable here is one).
        # Another user is refused here, before any filter or tag can turn them into text (|lower, firstof, cycle…).
        if not (_FACTS.get(type(obj)) or _facts(obj))[_F_PLAIN] and _holds_other_user(context, obj):
            return _log_refusal(context, self.token, 'user')
        for func, args in self.filters:
            structural = func in STRUCTURAL_FILTERS
            if not structural and not _printable(context, obj):
                return _log_refusal(context, self.token, getattr(func, '__name__', 'filter'))
            arg_vals = []
            for lookup, arg in args:
                if not lookup:
                    arg_vals.append(mark_safe(arg))
                else:
                    value = arg.resolve(context)
                    if _holds_other_user(context, value):
                        return _log_refusal(context, self.token, 'user')
                    if not structural and not _printable(context, value):
                        return _log_refusal(context, self.token, getattr(func, '__name__', 'filter'))
                    arg_vals.append(value)
            if func in DICTSORT_FILTERS and not _dictsort_allowed(obj, arg_vals[0] if arg_vals else None):
                return _log_refusal(context, self.token, getattr(func, '__name__', 'filter'))
            if getattr(func, 'expects_localtime', False):
                obj = template_localtime(obj, context.use_tz)
            if getattr(func, 'needs_autoescape', False):
                new_obj = func(obj, autoescape=context.autoescape, *arg_vals)
            else:
                new_obj = func(obj, *arg_vals)
            if getattr(func, 'is_safe', False) and isinstance(obj, SafeData):
                obj = mark_safe(new_obj)
            else:
                obj = new_obj
            facts = _FACTS.get(type(obj)) or _facts(obj)  # plain values (most filter results: strings, numbers) pass all three by class
            if not facts[_F_PLAIN] and (_blocked(obj, False, facts) or _holds_other_user(context, obj)
                                        or _refused_value(obj, facts)):
                return _log_refusal(context, self.token, getattr(func, '__name__', 'filter'))
        return obj


class SafePrintedFilterExpression(SafeFilterExpression):
    """A SafeFilterExpression whose value a tag turns into text (firstof, cycle, trans, blocktrans): a value that is
    not printable (_printable) renders ''."""

    __slots__ = ()

    def resolve(self, context, ignore_failures=False):
        obj = super().resolve(context, ignore_failures)
        if not _printable(context, obj):
            return _log_refusal(context, self.token, 'print')
        return obj


def _tag_argument_allowed(context, value):
    """May a simple or inclusion tag receive `value`? A tag may turn any argument into text, in its output or in an
    exception message that ends up in a log (org rule 1): so only printable values (_printable), the request
    (HttpRequest), and model rows that hold no personal data of their own (not a user, not an address, not an
    untrusted type, and, for a shopper-owned row, only the shopper's own). Anything else reaches the tag as ''."""
    by_class = _tag_argument_class(type(value))
    if by_class is not None:
        return by_class  # most arguments (numbers, strings, the request, catalogue rows): one dict lookup
    # The request: an HttpRequest is only ever the real one (a template can't make one), and a nested store render
    # ({% render_product %} flattens into a plain Context) has no Context.request to compare it with.
    if value is None or isinstance(value, HttpRequest) or _printable(context, value):
        return True
    if not isinstance(value, models.Model):
        return False
    facts = _facts(value)
    if facts[_F_USER] or facts[_F_ADDRESS] or facts[_F_UNTRUSTED] or _owner_trust(context, value) is False:
        return False
    return not _holds_other_user(context, value)


def _tag_argument_class(cls):
    """_tag_argument_allowed for every instance of `cls`: True (None, the request, a class _printable always allows),
    False (a leaf class _printable always refuses that is not a model), or None when the object decides (models,
    containers, and any class that can lie about its class: _overrides_class). Cached per class, as
    _printable_class."""
    answer = _TAG_ARGUMENT_CLASSES.get(cls, _UNSEEN)
    if answer is _UNSEEN:
        if _overrides_class(cls):
            answer = None
        elif cls is type(None) or issubclass(cls, HttpRequest):
            answer = True
        else:
            verdict, structure = _printable_class(cls)
            if verdict:
                answer = True
            elif verdict is False and structure == _STRUCT_LEAF and not issubclass(cls, models.Model):
                answer = False
            else:
                answer = None
        _TAG_ARGUMENT_CLASSES[cls] = answer
    return answer


_TAG_ARGUMENT_CLASSES = {}  # class -> True, False or None (see _tag_argument_class)


class SafeTagArgFilterExpression(SafeFilterExpression):
    """An argument of a simple or inclusion tag (any library) in a store template: a value _tag_argument_allowed
    refuses becomes '' before the tag sees it (logged once, without the value)."""

    __slots__ = ()

    def resolve(self, context, ignore_failures=False):
        obj = super().resolve(context, ignore_failures)
        if not _tag_argument_allowed(context, obj):
            return _log_refusal(context, self.token, 'tag-argument')
        return obj


class SafeURLNode(URLNode):
    """{% url %} in a store template: reverse() turns every argument into text, so each must be printable. A refused
    argument renders the whole tag as '' (and `as var` binds ''), never raising: the page still renders. An unknown view
    name keeps Django's own behaviour. render() is Django 5.2's URLNode.render with that check added; re-check this
    copy when Django is upgraded."""

    def render(self, context):
        from django.urls import NoReverseMatch, reverse

        args = [arg.resolve(context) for arg in self.args]
        kwargs = {k: v.resolve(context) for k, v in self.kwargs.items()}
        for value in list(args) + list(kwargs.values()):
            if not _printable(context, value):
                _log_refusal(context, 'url', 'print')
                if self.asvar:
                    context[self.asvar] = ''
                return ''
        view_name = self.view_name.resolve(context)
        if not _printable(context, view_name):  # reverse() would put str(view_name) in NoReverseMatch's message
            _log_refusal(context, 'url', 'view-name')
            if self.asvar:
                context[self.asvar] = ''
            return ''
        try:
            current_app = context.request.current_app
        except AttributeError:
            try:
                current_app = context.request.resolver_match.namespace
            except AttributeError:
                current_app = None
        url = ''
        try:
            url = reverse(view_name, args=args, kwargs=kwargs, current_app=current_app)
        except NoReverseMatch:
            if self.asvar is None:
                raise
        if self.asvar:
            context[self.asvar] = url
            return ''
        if context.autoescape:
            url = conditional_escape(url)
        return url


class SafeBlockTranslateNode(BlockTranslateNode):
    """{% blocktrans %} in a store template: a body variable read straight from the context ({{ x }} inside the tag,
    bound earlier by {% with %} or {% for %}) renders '' unless printable. `with`/`count` values are
    SafePrintedFilterExpressions."""

    def render(self, context, nested=False):
        names = {token.contents for token in list(self.singular) + list(self.plural or ())
                 if token.token_type == TokenType.VAR}
        hidden = {name: '' for name in names
                  if name not in self.extra_context and name != self.countervar
                  and not _printable(context, context.get(name))}
        for name in hidden:
            _log_refusal(context, name, 'print')
        with context.push(hidden):
            return super().render(context, nested)


class SafeVariableNode(VariableNode):
    """{{ … }} output in a store template: printing another user (str() is the username), a container holding one, or
    any value that is not printable (_printable) renders ''. Tags and filters still receive the real objects."""

    def render(self, context):
        try:
            output = self.filter_expression.resolve(context)
        except UnicodeDecodeError:
            return ''
        if _prints_by_class(type(output)):
            return render_value_in_context(output, context)  # most output (strings, numbers): one dict lookup
        if _holds_other_user(context, output):
            return _log_refusal(context, self.filter_expression.token, 'user')
        if not _printable(context, output):
            return _log_refusal(context, self.filter_expression.token, 'print')
        return render_value_in_context(output, context)


_PRINTING_TAG_NODES = (FirstOfNode, CycleNode, TranslateNode, BlockTranslateNode, URLNode, TagHelperNode)


def _prints_by_class(cls):
    """True when every instance of `cls` passes both SafeVariableNode checks by class alone: _printable_class allows it
    as a leaf, and _user_class says it is never a user nor holds one. False means: run the checks on the object
    (classes that can lie about their class get verdict None from _printable_class, so always False here)."""
    answer = _PRINTS_BY_CLASS.get(cls)
    if answer is None:
        verdict, structure = _printable_class(cls)
        answer = _PRINTS_BY_CLASS[cls] = (verdict is True and structure == _STRUCT_LEAF
                                          and _user_class(cls) == (_STRUCT_LEAF, False))
    return answer


_PRINTS_BY_CLASS = {}  # class -> bool (see _prints_by_class)


def _is_custom_tag_node(cls):
    """A tag node from a library outside Django itself (Oscar's, this project's): its arguments are tag arguments."""
    return isinstance(cls, type) and issubclass(cls, Node) and not cls.__module__.startswith('django.')


def _tag_argument_expressions(node):
    """FilterExpressions a tag node holds as arguments: TagHelperNode args/kwargs, else the node's own attributes
    (directly, or in a list, tuple or dict one level down: ThumbnailNode.options is a list of (key, expression))."""
    if isinstance(node, TagHelperNode):
        return list(node.args) + list(node.kwargs.values())
    found = []
    for value in vars(node).values():
        items = value.values() if isinstance(value, dict) else value if isinstance(value, (list, tuple)) else [value]
        for item in items:
            parts = item if isinstance(item, tuple) else (item,)
            found += [part for part in parts if isinstance(part, FilterExpression)]
    return found


def _mark_printing_tags(nodes):
    """Tags that turn their arguments into text get SafePrintedFilterExpressions (and blocktrans its safe node).
    `nodes` comes from the same walk as the variables (_iter_expressions), so tags nested in any library's block
    tag are found too."""
    printed = []
    for node in nodes:
        if isinstance(node, FirstOfNode):
            printed.extend(node.vars)
        elif isinstance(node, CycleNode):
            printed.extend(node.cyclevars)
        elif isinstance(node, TranslateNode):
            printed.append(node.filter_expression)
        elif isinstance(node, BlockTranslateNode):
            printed.extend(node.extra_context.values())
            if node.counter is not None:
                printed.append(node.counter)
            node.__class__ = SafeBlockTranslateNode
        elif type(node) is URLNode:
            node.__class__ = SafeURLNode
        elif isinstance(node, TagHelperNode) or _is_custom_tag_node(type(node)):
            # simple_tag and inclusion_tag nodes of every library, and every custom tag node outside Django itself
            # ({% oscar_thumbnail %} logs exceptions with str() of its source): their arguments are tag arguments.
            for expression in _tag_argument_expressions(node):
                if type(expression) is SafeFilterExpression:
                    expression.__class__ = SafeTagArgFilterExpression
    for expression in printed:
        if isinstance(expression, SafeFilterExpression):
            expression.__class__ = SafePrintedFilterExpression


_WALK_MODULES = ('django.template', 'oscar', 'apps.', 'primzel')
_NO_WALK = (str, bytes, Template, Origin, Engine, Loader, Library, Parser, Token, BaseContext)


def iter_variables(nodelist):
    """Every Variable in a compiled nodelist: {{ }}, filter arguments, tag arguments, if-conditions, and Variables a
    tag keeps in its own attributes. Walks every Node (whatever library it comes from), containers, and helper
    objects from Django's template package, Oscar and this project. Never walks into other templates or the engine."""
    for obj in _iter_expressions(nodelist):
        if isinstance(obj, Variable):
            yield obj


def iter_filter_expressions(nodelist):
    """Every FilterExpression in a compiled nodelist (same walk as iter_variables)."""
    for obj in _iter_expressions(nodelist):
        if isinstance(obj, FilterExpression):
            yield obj


_WALK_SKIP, _WALK_VARIABLE, _WALK_FILTER, _WALK_ITEMS, _WALK_VALUES, _WALK_ATTRS, _WALK_ATTRS_IF_DICT, _WALK_NONE = range(8)
_WALK_CLASSES = {}  # class -> (yield the object itself, how to walk it)


def _walk_class(cls):
    """How _iter_expressions treats an instance of `cls`, decided once per class with issubclass in the order of the
    per-object checks. None for a class that can lie about its class (a __class__ override): checked per object."""
    if cls in _WALK_CLASSES:
        return _WALK_CLASSES[cls]
    if _overrides_class(cls):
        answer = None
    elif issubclass(cls, _NO_WALK):
        answer = (False, _WALK_SKIP)
    else:
        yield_self = issubclass(cls, (VariableNode,) + _PRINTING_TAG_NODES) or _is_custom_tag_node(cls)
        if issubclass(cls, Variable):
            how = _WALK_VARIABLE
        elif issubclass(cls, FilterExpression):
            how = _WALK_FILTER
        elif issubclass(cls, (list, tuple, set, frozenset)):  # NodeList is a list
            how = _WALK_ITEMS
        elif issubclass(cls, dict):
            how = _WALK_VALUES
        elif issubclass(cls, Node):
            how = _WALK_ATTRS
        elif not issubclass(cls, type) and cls.__module__.startswith(_WALK_MODULES):
            how = _WALK_ATTRS_IF_DICT  # helper objects from Django's template package, Oscar and this project
        else:
            how = _WALK_NONE
        answer = (yield_self, how)
    _WALK_CLASSES[cls] = answer
    return answer


def _walk_object(obj):
    """_walk_class for one object, with isinstance (a class that overrides __class__)."""
    if isinstance(obj, _NO_WALK):
        return False, _WALK_SKIP
    yield_self = isinstance(obj, (VariableNode,) + _PRINTING_TAG_NODES) or _is_custom_tag_node(type(obj))
    if isinstance(obj, Variable):
        return yield_self, _WALK_VARIABLE
    if isinstance(obj, FilterExpression):
        return yield_self, _WALK_FILTER
    if isinstance(obj, (list, tuple, set, frozenset)):
        return yield_self, _WALK_ITEMS
    if isinstance(obj, dict):
        return yield_self, _WALK_VALUES
    if isinstance(obj, Node):
        return yield_self, _WALK_ATTRS
    if not isinstance(obj, type) and type(obj).__module__.startswith(_WALK_MODULES):
        return yield_self, _WALK_ATTRS_IF_DICT
    return yield_self, _WALK_NONE


def _iter_expressions(nodelist):
    """Depth-first, in source order, over everything reachable from `nodelist` (see iter_variables). No depth limit:
    nesting must never leave a variable unguarded. Each object is visited once (cycles end), and an explicit stack
    keeps deep templates within Python's recursion limit."""
    seen = set()
    stack = [nodelist]
    while stack:
        obj = stack.pop()
        answer = _walk_class(type(obj))
        yield_self, how = answer if answer is not None else _walk_object(obj)
        if how == _WALK_SKIP or id(obj) in seen:
            continue
        seen.add(id(obj))
        if yield_self:
            yield obj
        if how == _WALK_VARIABLE:
            yield obj
        elif how == _WALK_FILTER:
            yield obj
            if isinstance(obj.var, Variable):
                yield obj.var
            for _func, args in obj.filters:
                for lookup, arg in args:
                    if lookup:
                        yield arg
        elif how == _WALK_ITEMS:
            stack.extend(reversed(list(obj)))
        elif how == _WALK_VALUES:
            stack.extend(reversed(list(obj.values())))
        elif how == _WALK_ATTRS or (how == _WALK_ATTRS_IF_DICT and hasattr(obj, '__dict__')):
            stack.extend(reversed(list(vars(obj).values())))


def _field(row, name):
    return row.get(name) if isinstance(row, Mapping) else getattr(row, name, None)


def project_payment_methods(value):
    """Plain dicts with PAYMENT_METHOD_FIELDS and payment_gateway={'slug': …}: never model objects, never secrets.
    Accepts the PaymentMethod queryset from the store context processor, any iterable of rows, or an earlier
    projection (a nested store template projects again). Anything else gives []."""
    if isinstance(value, models.QuerySet):
        if _unsafe_queryset(value):
            return []
        value = value.select_related('payment_gateway')  # one query, as the platform footer's own loop
    elif isinstance(value, (str, bytes)) or not hasattr(value, '__iter__'):
        return []
    rows = []
    for row in value:
        gateway = _field(row, 'payment_gateway')
        projected = {name: _field(row, name) for name in PAYMENT_METHOD_FIELDS}
        projected['payment_gateway'] = {'slug': _field(gateway, 'slug') if gateway is not None else None}
        rows.append(projected)
    return rows


def _store_builtins(engine):
    """The engine's builtin libraries without STORE_REFUSED_BUILTIN_TAGS: using one is an 'Invalid block tag'
    TemplateSyntaxError at compile time. Cached per engine and builtins list."""
    builtins = engine.template_builtins
    cache = _type_cache.setdefault('store_builtins', {})
    key = (id(engine), tuple(id(lib) for lib in builtins))
    cached = cache.get(key)
    if cached is None:
        cached = []
        for lib in builtins:
            if STORE_REFUSED_BUILTIN_TAGS & set(lib.tags):
                narrowed = Library()
                narrowed.tags = {name: tag for name, tag in lib.tags.items() if name not in STORE_REFUSED_BUILTIN_TAGS}
                narrowed.filters = dict(lib.filters)
                lib = narrowed
            cached.append(lib)
        if len(cache) > 64:
            cache.clear()
        cache[key] = cached = (cached, builtins)  # keep the source list alive so its ids stay unique
    return cached[0]


class StoreRenderError(Exception):
    """Any exception raised while rendering a store-tier template, replaced by this one: a generic class with a fixed
    message naming only the original class (the template name is logged once, by StoreTierTemplate._render). The
    original exception is neither the cause nor the context, so Django's error page, logging and Sentry never see its
    message (which may quote a value the template passed to a tag: customer data, org rule 1)."""

    def __init__(self, original):
        super().__init__(f'A store theme template failed to render ({original.__name__}).')


class StoreTierTemplate(Template):
    """A template from a store-tier theme. Its variables are SafeVariables and its filter expressions
    SafeFilterExpressions; it renders with a reduced context.

    It compiles with only THEME_STORE_ALLOWED_TAG_LIBRARIES loadable and refuses {% debug %}, so the upload lint is
    not the only line of defence.
    """

    def compile_nodelist(self):
        # Django 5.2's Template.compile_nodelist, with the tag libraries narrowed to the store allow-list.
        allowed = settings.THEME_STORE_ALLOWED_TAG_LIBRARIES
        libraries = {name: lib for name, lib in self.engine.template_libraries.items() if name in allowed}
        lexer = DebugLexer(self.source) if self.engine.debug else Lexer(self.source)
        parser = Parser(lexer.tokenize(), libraries, _store_builtins(self.engine), self.origin)
        try:
            nodelist = parser.parse()
            self.extra_data = parser.extra_data
            if nodelist.get_nodes_by_type(DebugNode):
                raise TemplateSyntaxError('{% debug %} is not allowed in store themes.')
        except Exception as e:
            if self.engine.debug and getattr(e, 'token', None) is not None:
                e.template_debug = self.get_exception_info(e, e.token)
            raise
        for block in nodelist.get_nodes_by_type(BlockNode):
            block.store_tier = True  # {% scriptblock %} (integrations_tags) never renders a store-tier block
        printing = []
        for obj in _iter_expressions(nodelist):
            if isinstance(obj, Variable):
                obj.__class__ = SafeVariable
            elif isinstance(obj, FilterExpression):
                obj.__class__ = SafeFilterExpression
            elif type(obj) is VariableNode:
                obj.__class__ = SafeVariableNode
            elif isinstance(obj, _PRINTING_TAG_NODES) or _is_custom_tag_node(type(obj)):
                printing.append(obj)
        _mark_printing_tags(printing)
        return nodelist

    def _render(self, context):
        # The outermost store render (in this call stack, whatever Context nested renders use: {% render_product %}
        # makes a new one) opens the shared-data memo; nested store renders reuse it; it ends with that render.
        outermost = _shared_memo.get() is None
        token = _shared_memo.set({}) if outermost else None
        seen_token = _guard_seen.set({}) if outermost else None
        failed = None
        try:
            return self._render_guarded(context)
        except StoreRenderError:
            raise  # already scrubbed by a nested store render
        except Exception as error:  # every class (NoReverseMatch, TemplateDoesNotExist, KeyError…); not BaseException
            failed = type(error)
        finally:
            if token is not None:
                _shared_memo.reset(token)
                _guard_seen.reset(seen_token)
        # Outside the except block, so the original exception (whose message may quote a value the template passed
        # to a tag or filter: customer data, org rule 1) is not chained to the one raised here.
        name = getattr(self.origin, 'template_name', None) or self.name or '-'
        logger.error('store_theme_render_error template=%s error=%s', name, failed.__name__)
        raise StoreRenderError(failed) from None

    def _render_guarded(self, context):
        allowed = settings.THEME_STORE_CONTEXT_ROOTS
        guard, index = self._enclosing_guard(context)
        if guard is not None:
            # A nested store render on the same Context ({% include %}, {% extends %}): everything below the enclosing
            # render's guard dict was checked by it, and is shadowed by it where refused. Only names pushed above it
            # since, or written into or deleted from it (context[name] = … by a tag), need checking.
            names = set(guard.dirty)
            for layer in context.dicts[index + 1:]:
                names.update(layer)
            values = {name: context.get(name) for name in names}
        else:
            values = context.flatten()
        hidden = self._hidden(values, allowed)
        # One pushed dict shadows every other name ('' renders empty and is falsy), so platform templates this one
        # extends or includes see the reduced context too. render_context and block context are untouched; the
        # caller's context is restored on exit.
        if guard is None or 'payment_methods' in values:
            flat_methods = values.get('payment_methods') if guard is not None else context.get('payment_methods')
            # isinstance(lazy, str) would read lazy.__class__ and so evaluate it: a nested store render
            # ({% render_product %} flattens the outer context) gets the outer render's lazy projection, and must not
            # force it.
            is_lazy = isinstance(flat_methods, LazyObject)  # type() check only: never evaluates
            if ('payment_methods' not in hidden and flat_methods is not None
                    and (is_lazy or not isinstance(flat_methods, str))):
                # Lazy (identity checks only, so an outer projection isn't forced): no query unless the template uses
                # it.
                hidden['payment_methods'] = SimpleLazyObject(lambda: project_payment_methods(flat_methods))
        previous = getattr(context, STORE_TEMPLATE_ATTR, None)
        setattr(context, STORE_TEMPLATE_ATTR, getattr(self.origin, 'name', None) or self.name)
        # Shopper and trusted roots are set once, by the outermost store render, and never from context values a
        # template could rebind ({% include … with request=… %}). A lazy user stays lazy here.
        outermost = getattr(context, TRUSTED_ROOTS_ATTR, None) is None
        if outermost:
            setattr(context, REQUEST_USER_ATTR, getattr(getattr(context, 'request', None), 'user', None))
            setattr(context, TRUSTED_ROOTS_ATTR, {name: values[name] for name in PERSONAL_DATA_ROOTS - {'request'}
                                                  if name in values and name not in hidden})
            setattr(context, TRUSTED_OBJECTS_ATTR, {})
        guards = getattr(context, GUARDS_ATTR, None)
        if guards is None:
            guards = []
            setattr(context, GUARDS_ATTR, guards)
        try:
            with context.push(hidden) as pushed:
                pushed.__class__ = _GuardDict
                pushed.dirty = set()
                guards.append(pushed)
                try:
                    return super()._render(context)
                finally:
                    guards.pop()
        finally:
            setattr(context, STORE_TEMPLATE_ATTR, previous)
            if outermost:
                setattr(context, REQUEST_USER_ATTR, None)
                setattr(context, TRUSTED_ROOTS_ATTR, None)
                setattr(context, TRUSTED_OBJECTS_ATTR, None)

    @staticmethod
    def _enclosing_guard(context):
        """(guard dict, its index) of the store render this one is nested in, on this same Context and still on its
        stack, or (None, None): the outermost render, or a nested render on a new Context ({% render_product %},
        {% include … only %})."""
        if getattr(context, TRUSTED_ROOTS_ATTR, None) is None:
            return None, None
        guards = getattr(context, GUARDS_ATTR, None)
        if not guards:
            return None, None
        guard = guards[-1]
        index = guard.index_in(context)
        return (guard, index) if index is not None else (None, None)

    @staticmethod
    def _hidden(values, allowed):
        """{name: ''} for the names in `values` a store template may not see: not in THEME_STORE_CONTEXT_ROOTS, or
        holding shared data. Lazy values (user, csrf_token) are not forced here: that could add a query or set the CSRF
        cookie; if one wraps shared data, SafeVariable refuses it when the template uses it. Names this outermost
        render already let through with this very object (by identity, reference held) are not checked again: nested
        store templates (the product card in every {% render_product %}) see the same values. The answer depends only
        on the name and the object, as in holds_shared's memo."""
        seen = _guard_seen.get()
        hidden = {}
        for name, value in values.items():
            if name not in allowed:
                hidden[name] = ''
            elif seen is not None and seen.get(name, _UNSEEN) is value:
                continue
            elif not isinstance(value, LazyObject) and holds_shared(value):
                hidden[name] = ''
            elif seen is not None and len(seen) < _SHARED_MEMO_MAX:
                seen[name] = value
        return hidden

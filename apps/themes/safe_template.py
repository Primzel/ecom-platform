"""Render-time guard for store-tier templates. Store templates are untrusted: they see a reduced context, and every
variable lookup refuses private names, dangerous attributes and anything in the public (shared) schema.

See "Template and JS safety -> Threat 1" in docs/superpowers/specs/2026-12-24-store-uploaded-themes-design.md.
Platform and partner templates never pass through here. Template tags still receive real objects: they are platform
code. Everything here is module-level and adds no database queries.
"""
import inspect
import logging
from collections.abc import Mapping, MappingView, Sequence
from types import ModuleType

from django.conf import LazySettings, Settings, settings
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
from django.template.context import BaseContext
from django.template.defaulttags import DebugNode
from django.template.engine import Engine
from django.template.exceptions import TemplateSyntaxError
from django.template.library import Library
from django.template.loader_tags import BlockNode
from django.template.loaders.base import Loader
from django.utils.functional import LazyObject, SimpleLazyObject
from django.utils.safestring import SafeData, mark_safe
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
# object, never the name: a shopper-owned row (UserAddress, WishList) whose owner column is the shopper, and an address
# this render already reached on a trusted path (TRUSTED_OBJECTS_ATTR).
PERSONAL_DATA_FIELDS = frozenset({'email', 'guest_email', 'phone_number', 'phone', 'mobile', 'name',
                                  'line1', 'line2', 'line3', 'line4', 'postcode', 'state'})
PERSONAL_DATA_ROOTS = frozenset({'user', 'request', 'order', 'basket'})
# Trust is per step: the current object is trusted only if it is a trusted root, or was reached from a trusted object
# by one of these attribute steps (request.user, request.basket, basket.owner, order.user, *.shipping_address,
# *.billing_address). Any other step (lines, a manager, queryset, index) drops trust for the rest of the chain, as does
# reaching a catalogue model or a review. An Oscar address may be read only while trusted.
OWNED_ATTRIBUTES = frozenset({'user', 'basket', 'owner', 'shipping_address', 'billing_address'})
_type_cache = {}

# Shopper-owned rows: a UserAddress (user_id) or a WishList (owner_id) is trusted exactly when its owner column is the
# real shopper's pk (REQUEST_USER_ATTR), checked on the item itself at every step that reaches one, however it was
# reached (`{% for address in addresses %}`, an index, a crafted list). One that fails the check is refused like an
# untrusted address: every lookup on it renders ''. No shopper (no real request, anonymous) owns nothing.
# Addresses the guard itself reached on a trusted path (order.shipping_address) are remembered by identity for the
# rest of the outermost store render, so `{% with address=order.shipping_address %}` keeps its trust. Never by name:
# a rebound name holding another object is not in the registry. Bounded; when full, nothing more is trusted.
TRUSTED_OBJECTS_ATTR = 'primzel_store_trusted_objects'
TRUSTED_OBJECTS_MAX = 1000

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


def _owned_types():
    """(model, owner column) for shopper-owned rows. Resolved once per process."""
    types = _type_cache.get('owned')
    if types is None:
        from oscar.core.loading import get_model
        types = _type_cache['owned'] = ((get_model('address', 'UserAddress'), 'user_id'),
                                        (get_model('wishlists', 'WishList'), 'owner_id'))
    return types


def _owned_row(value):
    """The owner column of a shopper-owned row, or None if `value` is not one."""
    for model, column in _owned_types():
        if isinstance(value, model):
            return column
    return None


def _shopper_pk(context):
    """pk of the real request's authenticated user, or None. Forces the lazy user only when called."""
    request_user = getattr(context, REQUEST_USER_ATTR, None)
    if request_user is None or not isinstance(request_user, _user_types()[0]):
        return None
    return request_user.pk


def _owned_by_shopper(context, value, column):
    pk = _shopper_pk(context)
    return pk is not None and getattr(value, column, None) == pk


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


def _reflected_lookup(current, bit):
    """Form data, bound field values and QueryDicts hold what the shopper sent: never readable from a store template
    (`{{ form.q }}` and `{{ field.label }}` still render: escaped widgets and labels are platform code)."""
    types = _type_cache.get('reflected')
    if types is None:
        from django.forms import BaseForm
        from django.forms.boundfield import BoundField
        from django.http import QueryDict
        types = _type_cache['reflected'] = (BaseForm, BoundField, QueryDict)
    form, bound, query_dict = types
    if isinstance(current, form):
        return bit in FORM_REFLECTED
    if isinstance(current, bound):
        return bit in BOUND_FIELD_REFLECTED
    return isinstance(current, query_dict)


def _still_trusted(previous_trusted, part, value):
    """Whether the object reached by `part` from a (trusted or not) object is itself trusted."""
    return (previous_trusted and part in OWNED_ATTRIBUTES and not isinstance(value, _QUERYSET_TYPES)
            and not isinstance(value, _untrusted_types()))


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
    Values and raw querysets count as unsafe too (see _unsafe_queryset)."""
    return _contains(value, lambda item: touches_shared_schema(item) or _unsafe_queryset(item))


def _holds_other_user(context, value):
    """True if `value` is, or holds, a user other than the shopper rendering the page."""
    types = _user_types()
    return _contains(value, lambda item: isinstance(item, types) and not (
        isinstance(item, types[1]) or _is_request_user(context, item)))


def _contains(value, predicate):
    """True if predicate(item) holds for `value` or anything inside it, at any depth up to _HOLDS_SHARED_DEPTH.

    Walks Mapping keys and values, MappingViews, sets, Sequences (lists, tuples, custom sequences; not strings or ranges) and a
    Page's object_list. Querysets, managers and generators are never iterated (no queries, nothing consumed): a
    queryset is judged by its model. A container nested deeper than the limit, or more than _HOLDS_SHARED_BUDGET
    elements in one check, fails closed. Cost: at most one isinstance chain per element, bounded by the budget.
    """
    budget = [_HOLDS_SHARED_BUDGET]

    def walk(item, depth):
        if predicate(item):
            return True
        if isinstance(item, Page):
            item = item.object_list
            if predicate(item):
                return True
        if isinstance(item, _NOT_CONTAINERS) or isinstance(item, (models.QuerySet, BaseManager, RawQuerySet)):
            return False
        if isinstance(item, Mapping):
            children = [part for pair in item.items() for part in pair]  # keys too: {tenant: 1}
        elif isinstance(item, (MappingView, set, frozenset, Sequence)):
            children = item
        else:
            return False
        if depth >= _HOLDS_SHARED_DEPTH:
            return len(children) > 0
        for child in children:
            budget[0] -= 1
            if budget[0] < 0 or walk(child, depth + 1):
                return True
        return False

    return walk(value, 0)


def _blocked(value, is_root):
    """True if a lookup or filter may not produce `value`."""
    if not is_root and isinstance(value, _INTERNAL_TYPES):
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
            for index, bit in enumerate(self.lookups):
                if is_denied_name(bit) or is_request_body(current, bit, index, self.lookups[0]):
                    return self._refuse(context, bit)
                if index and _reflected_lookup(current, bit):
                    return self._refuse(context, bit)
                if index and not trusted and (isinstance(current, _address_types()) or _owned_row(current)):
                    return self._refuse(context, bit)
                if index and bit in PERSONAL_DATA_FIELDS and not _personal_lookup_allowed(current, bit, trusted):
                    return self._refuse(context, bit)
                if isinstance(current, _QUERYSET_TYPES) and not (bit in QUERYSET_ALLOWED_LOOKUPS or bit.isdigit()):
                    return self._refuse(context, bit)
                if index and isinstance(current, _user_types()) and not _user_lookup_allowed(context, current, bit):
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
                if _blocked(current, is_root=index == 0):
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
                    if _blocked(current, is_root=False):
                        return self._refuse(context, bit)
                if index == 0:
                    trusted = ((bit in PERSONAL_DATA_ROOTS and _is_trusted_root(context, bit, current))
                               or _carried_trust(context, current))
                else:
                    trusted = _still_trusted(trusted, bit, current)
                column = _owned_row(current)
                if column is not None:  # the owner column decides, whatever the path said
                    trusted = _owned_by_shopper(context, current, column)
            if trusted and isinstance(current, _address_types()):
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
        if _holds_other_user(context, obj):
            return _log_refusal(context, self.token, 'user')
        for func, args in self.filters:
            arg_vals = []
            for lookup, arg in args:
                if not lookup:
                    arg_vals.append(mark_safe(arg))
                else:
                    value = arg.resolve(context)
                    if _holds_other_user(context, value):
                        return _log_refusal(context, self.token, 'user')
                    arg_vals.append(value)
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
            if _blocked(obj, is_root=False) or _holds_other_user(context, obj):
                return _log_refusal(context, self.token, getattr(func, '__name__', 'filter'))
        return obj


class SafeVariableNode(VariableNode):
    """{{ … }} output in a store template: printing another user (str() is the username), or a container holding
    one, renders ''. Tags and filters still receive the real objects."""

    def render(self, context):
        try:
            output = self.filter_expression.resolve(context)
        except UnicodeDecodeError:
            return ''
        if _holds_other_user(context, output):
            return _log_refusal(context, self.filter_expression.token, 'user')
        return render_value_in_context(output, context)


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


def _iter_expressions(nodelist):
    seen = set()

    def walk(obj, depth=0):
        if depth > 12 or id(obj) in seen or isinstance(obj, _NO_WALK):
            return
        seen.add(id(obj))
        if isinstance(obj, VariableNode):
            yield obj
        if isinstance(obj, Variable):
            yield obj
        elif isinstance(obj, FilterExpression):
            yield obj
            if isinstance(obj.var, Variable):
                yield obj.var
            for _func, args in obj.filters:
                for lookup, arg in args:
                    if lookup:
                        yield arg
        elif isinstance(obj, (list, tuple, set, frozenset)):  # NodeList is a list
            for item in obj:
                yield from walk(item, depth + 1)
        elif isinstance(obj, dict):
            for item in obj.values():
                yield from walk(item, depth + 1)
        elif isinstance(obj, Node) or (hasattr(obj, '__dict__') and not isinstance(obj, type)
                                       and type(obj).__module__.startswith(_WALK_MODULES)):
            for item in vars(obj).values():
                yield from walk(item, depth + 1)

    yield from walk(nodelist)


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
        parser = Parser(lexer.tokenize(), libraries, self.engine.template_builtins, self.origin)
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
        for obj in _iter_expressions(nodelist):
            if isinstance(obj, Variable):
                obj.__class__ = SafeVariable
            elif isinstance(obj, FilterExpression):
                obj.__class__ = SafeFilterExpression
            elif type(obj) is VariableNode:
                obj.__class__ = SafeVariableNode
        return nodelist

    def _render(self, context):
        allowed = settings.THEME_STORE_CONTEXT_ROOTS
        # Lazy values (user, csrf_token) are not forced here: that could add a query or set the CSRF cookie. If one
        # wraps shared data, SafeVariable refuses it when the template uses it.
        flat = context.flatten()
        hidden = {name: '' for name, value in flat.items()
                  if name not in allowed or (not isinstance(value, LazyObject) and holds_shared(value))}
        # One pushed dict shadows every other name ('' renders empty and is falsy), so platform templates this one
        # extends or includes see the reduced context too. render_context and block context are untouched; the
        # caller's context is restored on exit.
        flat_methods = context.get('payment_methods')
        if 'payment_methods' not in hidden and flat_methods is not None and not isinstance(flat_methods, str):
            # Lazy (identity checks only, so an outer projection isn't forced): no query unless the template uses it.
            hidden['payment_methods'] = SimpleLazyObject(lambda: project_payment_methods(flat_methods))
        previous = getattr(context, STORE_TEMPLATE_ATTR, None)
        setattr(context, STORE_TEMPLATE_ATTR, getattr(self.origin, 'name', None) or self.name)
        # Shopper and trusted roots are set once, by the outermost store render, and never from context values a
        # template could rebind ({% include … with request=… %}). A lazy user stays lazy here.
        outermost = getattr(context, TRUSTED_ROOTS_ATTR, None) is None
        if outermost:
            setattr(context, REQUEST_USER_ATTR, getattr(getattr(context, 'request', None), 'user', None))
            setattr(context, TRUSTED_ROOTS_ATTR, {name: flat[name] for name in PERSONAL_DATA_ROOTS - {'request'}
                                                  if name in flat and name not in hidden})
            setattr(context, TRUSTED_OBJECTS_ATTR, {})
        try:
            with context.push(hidden):
                return super()._render(context)
        finally:
            setattr(context, STORE_TEMPLATE_ATTR, previous)
            if outermost:
                setattr(context, REQUEST_USER_ATTR, None)
                setattr(context, TRUSTED_ROOTS_ATTR, None)
                setattr(context, TRUSTED_OBJECTS_ATTR, None)

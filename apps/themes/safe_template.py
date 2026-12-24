"""Render-time guard for store-tier templates. Store templates are untrusted: they see a reduced context, and every
variable lookup refuses private names, dangerous attributes and anything in the public (shared) schema.

See "Template and JS safety -> Threat 1" in docs/superpowers/specs/2026-12-24-store-uploaded-themes-design.md.
Platform and partner templates never pass through here. Template tags still receive real objects: they are platform
code. Everything here is module-level and adds no database queries.
"""
import inspect
import logging
from types import ModuleType

from django.conf import LazySettings, Settings, settings
from django.db import models
from django.db.models.manager import BaseManager
from django.db.models.query import RawQuerySet
from django.template.base import (
    DebugLexer, FilterExpression, Lexer, Node, NodeList, Origin, Parser, Template, Token, Variable,
    VariableDoesNotExist,
)
from django.template.base import logger as django_logger
from django.template.backends.base import BaseEngine
from django.template.context import BaseContext
from django.template.defaulttags import DebugNode
from django.template.engine import Engine
from django.template.exceptions import TemplateSyntaxError
from django.template.library import Library
from django.template.loaders.base import Loader
from django.utils.functional import LazyObject

logger = logging.getLogger('primzel.themes')

# The brief's names, plus request.environ (the WSGI environ: under runserver it copies os.environ, secrets included),
# request.headers (Cookie, Authorization) and the user's session auth hashes (derived from the password hash).
DENIED_NAMES = frozenset({'objects', 'tenant', 'schema_name', 'session', 'META', 'COOKIES', 'password',
                          'site', 'domain_url', 'domains',
                          'environ', 'headers', 'get_session_auth_hash', 'get_session_auth_fallback_hash'})

# Template machinery, settings and modules a lookup may never step into: {{ block.context.dicts }} would reach the
# unreduced context, {{ form.renderer.engine.engine }} the template engine.
_INTERNAL_TYPES = (BaseContext, Node, NodeList, Template, Origin, Engine, BaseEngine, Loader, Library, Parser,
                   LazySettings, Settings, ModuleType)
_SEQUENCE_TYPES = (list, tuple, set, frozenset)

# Refusals are logged once per (template, variable, part). Bounded so a hostile theme can't grow it without limit.
_logged = set()
_LOGGED_MAX = 10000
# The store template being rendered, kept on the Context object (not in it, so templates can't read it) for logs.
STORE_TEMPLATE_ATTR = 'primzel_store_template'


def is_denied_name(part):
    return part.startswith('_') or part in DENIED_NAMES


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


def _blocked(value, is_root):
    """True if a lookup may not produce `value`."""
    if touches_shared_schema(value):
        return True
    if not is_root and isinstance(value, _INTERNAL_TYPES):
        return True
    # A plain list or dict of shared objects would render their reprs ({{ product.stores }}). Shallow only;
    # querysets and generators are not iterated here.
    if isinstance(value, _SEQUENCE_TYPES):
        return any(touches_shared_schema(item) for item in value)
    if isinstance(value, dict):
        return any(touches_shared_schema(item) for item in value.values())
    return False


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
            for index, bit in enumerate(self.lookups):
                if is_denied_name(bit):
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
        key = (getattr(context, STORE_TEMPLATE_ATTR, None) or '-', self.var, part)
        if key not in _logged:
            if len(_logged) >= _LOGGED_MAX:
                _logged.clear()
            _logged.add(key)
            logger.warning('store_theme_lookup_refused template=%s variable=%s part=%s', *key)
        return ''


_WALK_MODULES = ('django.template', 'oscar', 'apps.', 'primzel')
_NO_WALK = (str, bytes, Template, Origin, Engine, Loader, Library, Parser, Token, BaseContext)


def iter_variables(nodelist):
    """Every Variable in a compiled nodelist: {{ }}, filter arguments, tag arguments, if-conditions, and Variables a
    tag keeps in its own attributes. Walks every Node (whatever library it comes from), containers, and helper
    objects from Django's template package, Oscar and this project. Never walks into other templates or the engine."""
    seen = set()

    def walk(obj, depth=0):
        if depth > 12 or id(obj) in seen or isinstance(obj, _NO_WALK):
            return
        seen.add(id(obj))
        if isinstance(obj, Variable):
            yield obj
        elif isinstance(obj, FilterExpression):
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


class StoreTierTemplate(Template):
    """A template from a store-tier theme. Its variables are SafeVariables; it renders with a reduced context.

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
        for variable in iter_variables(nodelist):
            variable.__class__ = SafeVariable
        return nodelist

    def _render(self, context):
        allowed = settings.THEME_STORE_CONTEXT_ROOTS
        # Lazy values (user, csrf_token) are not forced here: that could add a query or set the CSRF cookie. If one
        # wraps shared data, SafeVariable refuses it when the template uses it.
        hidden = {name: '' for name, value in context.flatten().items()
                  if name not in allowed or (not isinstance(value, LazyObject) and touches_shared_schema(value))}
        # One pushed dict shadows every other name ('' renders empty and is falsy), so platform templates this one
        # extends or includes see the reduced context too. render_context and block context are untouched; the
        # caller's context is restored on exit.
        previous = getattr(context, STORE_TEMPLATE_ATTR, None)
        setattr(context, STORE_TEMPLATE_ATTR, getattr(self.origin, 'name', None) or self.name)
        try:
            with context.push(hidden):
                return super()._render(context)
        finally:
            setattr(context, STORE_TEMPLATE_ATTR, previous)

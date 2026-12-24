"""Store-tier template guard (apps.themes.safe_template) and the loader that applies it.

All data is obviously fake (ACME-TEST). Real public-schema objects (the test Tenant, Theme, ThemeVersion) are put in
the context under allowed root names to prove they never render.
"""
import re
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from django.apps import apps
from django.conf import settings
from django.template import Context, Engine, Template, TemplateSyntaxError, engines
from django.template.base import VariableNode
from django.template.loader import get_template, render_to_string
from django.template.loaders.locmem import Loader as LocMemLoader
from django.http import HttpRequest
from django.test import SimpleTestCase
from django.utils.module_loading import import_string

from apps.dashboard.configurable_menu.tests.utils import TenantTestCase
from apps.themes import safe_template
from apps.themes.models import Theme
from apps.themes.safe_template import SafeVariable, StoreTierTemplate, iter_variables, touches_shared_schema
from apps.themes.tests.helpers import unsaved_version
from multitenancy.models import Tenant

SECRET = 'ACME-TEST-SECRET-VALUE'


def django_engine():
    return engines['django'].engine


def store_render(source, context, engine=None):
    return StoreTierTemplate(source, engine=engine or django_engine()).render(Context(context))


def request_render(source, context, request, engine=None):
    """Render like a view does: the real request is the Context's `request` attribute (RequestContext sets it)."""
    ctx = Context(context)
    ctx.request = request
    return StoreTierTemplate(source, engine=engine or django_engine()).render(ctx)


def fake_request(tenant, **extra):
    values = dict(tenant=tenant, session={'acme_test_key': SECRET}, environ={'ACME_TEST_SECRET': SECRET},
                  headers={'Cookie': 'sessionid=' + SECRET}, META={'HTTP_COOKIE': SECRET}, COOKIES={'s': SECRET},
                  GET={'q': 'acme-test-query'}, POST={'q': 'acme-test-query'}, FILES={'f': 'acme-test-query'},
                  body='acme-test-query', get_full_path=lambda: '/acme-test/?q=acme-test-query',
                  build_absolute_uri=lambda: 'http://acme-test.example.test/', path_info='/acme-test/',
                  path='/acme-test/')
    values.update(extra)
    return SimpleNamespace(**values)


class ClearLogOnceMixin:
    def setUp(self):
        super().setUp()
        safe_template._logged.clear()


class DeniedRoutesTests(ClearLogOnceMixin, TenantTestCase):
    def context(self):
        return {
            'request': fake_request(self.tenant),
            'basket': SimpleNamespace(objects=SimpleNamespace(all=lambda: SECRET), num_lines=2),
            'user': SimpleNamespace(password=SECRET, username='acme-test-user',
                                    get_session_auth_hash=lambda: SECRET),
            'product': SimpleNamespace(title='ACME-TEST product'),
        }

    def test_denied_names_and_dangerous_attributes_render_empty(self):
        for source in ('{{ request.tenant }}', '{{ request.tenant.schema_name }}', '{{ basket.objects.all }}',
                       '{{ user.password }}', '{{ request.session.keys }}', '{{ request.session.acme_test_key }}',
                       '{{ request.environ.ACME_TEST_SECRET }}', '{{ request.headers.Cookie }}',
                       '{{ request.META.HTTP_COOKIE }}', '{{ request.COOKIES.s }}',
                       '{{ user.get_session_auth_hash }}', '{% if request.tenant %}leak{% endif %}',
                       '{% with t=request.tenant %}{{ t.schema_name }}{% endwith %}',
                       '{{ request.GET.q }}', '{{ request.POST.q }}', '{{ request.FILES.f }}',
                       '{{ request.get_full_path }}', '{{ request.build_absolute_uri }}', '{{ request.path_info }}'):
            with self.subTest(source=source):
                self.assertEqual(store_render(source, self.context()), '')

    def test_body_is_refused_on_a_request_only(self):
        context = self.context()
        context['product'] = SimpleNamespace(body='ACME-TEST article body')
        self.assertEqual(store_render('{{ request.body }}', context), '')
        self.assertEqual(store_render('{{ product.body }}', context), 'ACME-TEST article body')
        real = HttpRequest()
        real._body = SECRET.encode()
        self.assertEqual(store_render('{% with r=request %}{{ r.body }}{% endwith %}{{ request.body }}',
                                      {'request': real}), '')

    def test_reflected_sources_render_empty_and_form_widgets_render(self):
        from django import forms

        class SearchForm(forms.Form):
            q = forms.CharField(label='ACME-TEST label', required=False)

        form = SearchForm(data={'q': 'ACME-TEST-REFLECTED'})
        form.is_valid()
        context = self.context()
        context.update(search_form=form, form=form)
        context['request'].resolver_match = SimpleNamespace(kwargs={'url': SECRET})
        for source in ('{{ search_form.data.q }}', '{{ search_form.q.value }}', '{{ form.cleaned_data.q }}',
                       '{{ form.initial }}', '{{ request.resolver_match.kwargs.url }}',
                       '{% for f in form %}{{ f.value }}{{ f.data }}{{ f.initial }}{% endfor %}'):
            with self.subTest(source=source):
                self.assertEqual(store_render(source, context), '')
        self.assertIn('name="q"', store_render('{{ search_form.q }}', context))
        self.assertEqual(store_render('{% for field in form %}{{ field.label }}{% endfor %}', context),
                         'ACME-TEST label')

    def test_query_dict_lookups_are_refused_through_any_alias(self):
        from django.http import QueryDict
        query = QueryDict('q=ACME-TEST-REFLECTED')
        self.assertEqual(store_render('{{ product.q }}{{ product.urlencode }}', {'product': query}), '')

    def test_allowed_lookups_still_render(self):
        self.assertEqual(store_render('{{ user.username }}|{{ basket.num_lines }}|{{ request.path }}|'
                                      '{{ product.title }}', self.context()),
                         'acme-test-user|2|/acme-test/|ACME-TEST product')

    def test_underscore_names_are_rejected_at_compile_time(self):
        # Django itself refuses these when parsing, which is stricter than rendering empty.
        with self.assertRaises(TemplateSyntaxError):
            store_render('{{ product._meta.db_table }}', self.context())

    def test_alters_data_methods_are_not_called(self):
        calls = []

        def flush():
            calls.append(1)
            return SECRET
        flush.alters_data = True
        self.assertEqual(store_render('{{ basket.flush }}', {'basket': SimpleNamespace(flush=flush)}), '')
        self.assertEqual(calls, [])

    def test_template_internals_are_unreachable(self):
        engine = Engine(loaders=[('django.template.loaders.locmem.Loader', {
            'base.html': '{% block body %}{% endblock %}'})])
        source = ('{% extends "base.html" %}{% block body %}[{{ block.context.dicts }}|{{ block.origin }}|'
                  '{{ block.nodelist }}|{{ block.context.sandbox_secret }}]{% endblock %}')
        self.assertEqual(store_render(source, {'sandbox_secret': SECRET}, engine=engine), '[|||]')

    def test_engine_settings_and_modules_are_unreachable(self):
        from django.conf import settings as django_settings
        import os
        form = SimpleNamespace(renderer=SimpleNamespace(engine=engines['django'], raw=django_engine()),
                               conf=django_settings, os=os)
        source = ('[{{ form.renderer.engine.dirs }}|{{ form.renderer.raw.dirs }}|{{ form.conf.SECRET_KEY }}|'
                  '{{ form.os.environ }}]')
        self.assertEqual(store_render(source, {'form': form}), '[|||]')

    def test_debug_tag_is_refused(self):
        with self.assertRaises(TemplateSyntaxError):
            store_render('{% debug %}', {})

    def test_only_store_tag_libraries_can_be_loaded(self):
        with self.assertRaises(TemplateSyntaxError):
            store_render('{% load widget_tweaks %}', {})
        self.assertEqual(store_render('{% load i18n %}ok', {}), 'ok')


class SharedSchemaBarrierTests(ClearLogOnceMixin, TenantTestCase):
    def test_touches_shared_schema(self):
        self.assertTrue(touches_shared_schema(self.tenant))
        self.assertTrue(touches_shared_schema(Theme.objects.all()))
        self.assertTrue(touches_shared_schema(Theme.objects))
        self.assertTrue(touches_shared_schema(unsaved_version(tier='store')))
        self.assertTrue(touches_shared_schema(Tenant))
        self.assertFalse(touches_shared_schema(SimpleNamespace(name='ACME-TEST')))
        self.assertFalse(touches_shared_schema('ACME-TEST'))

    def test_shared_objects_under_allowed_names_render_empty(self):
        version = unsaved_version(name='acme-test-store-theme', tier='store')
        cases = [
            ('{{ product }}|{{ product.name }}|{{ product.schema_name }}', self.tenant),
            ('{{ product }}|{{ product.version }}|{{ product.theme.name }}', version),
            ('{{ product.count }}|{% for t in product %}[{{ t.name }}]{% endfor %}', Theme.objects.all()),
            ('{{ product.count }}|{{ product.all }}', Theme.objects),
        ]
        for source, value in cases:
            with self.subTest(source=source):
                self.assertEqual(store_render(source, {'product': value}).strip('|'), '')

    def test_steps_into_shared_objects_render_empty(self):
        product = SimpleNamespace(owner=self.tenant, title='ACME-TEST', stores=[self.tenant], kind=Tenant,
                                  themes=Theme.objects, version=unsaved_version(tier='store'))
        source = ('{{ product.title }}|{{ product.owner }}|{{ product.owner.name }}|{{ product.owner.domains }}|'
                  '{{ product.stores }}|{{ product.stores.0.name }}|{% for s in product.stores %}[{{ s.name }}]'
                  '{% endfor %}|{{ product.kind }}|{{ product.themes.count }}|{{ product.version.theme.name }}|'
                  '{% with o=product.owner %}{{ o.name }}{% endwith %}')
        self.assertEqual(store_render(source, {'product': product}), 'ACME-TEST' + '|' * 10)

    def test_containers_of_shared_objects_render_empty(self):
        product = SimpleNamespace(by_key={'a': self.tenant}, pair=(self.tenant,), title='ACME-TEST')
        self.assertEqual(store_render('{{ product.by_key }}|{{ product.by_key.a.name }}|{{ product.pair }}|'
                                      '{{ product.title }}', {'product': product}), '|||ACME-TEST')

    def test_root_value_that_is_shared_is_refused(self):
        # Names bound inside the template ({% for %}, {% with %}) bypass the context filter, so the variable itself
        # must refuse a shared root.
        variable = SafeVariable('t.name')
        self.assertEqual(variable.resolve(Context({'t': self.tenant})), '')
        self.assertEqual(SafeVariable('t').resolve(Context({'t': self.tenant})), '')


class ContextReductionTests(ClearLogOnceMixin, SimpleTestCase):
    def test_bound_names_work(self):
        products = [SimpleNamespace(title='ACME-TEST-1'), SimpleNamespace(title='ACME-TEST-2')]
        source = ('{% for p in products %}{{ p.title }};{% endfor %}'
                  '{% with t=product.title %}{{ t }}{% endwith %}{% if True and not False %}!{% endif %}')
        self.assertEqual(store_render(source, {'products': products, 'product': products[0]}),
                         'ACME-TEST-1;ACME-TEST-2;ACME-TEST-1!')

    def test_root_names_outside_the_allow_list_render_empty(self):
        context = {'settings': SECRET, 'perms': SECRET, 'sandbox_secret': SECRET, 'product': 'ACME-TEST'}
        source = ('[{{ settings }}|{{ perms }}|{{ sandbox_secret }}|{% if sandbox_secret %}leak{% endif %}|'
                  '{{ sandbox_secret|default:"empty" }}|{{ product }}]')
        self.assertEqual(store_render(source, context), '[||||empty|ACME-TEST]')

    def test_platform_templates_render_the_full_context(self):
        context = Context({'sandbox_secret': SECRET, 'request': SimpleNamespace(tenant=SimpleNamespace(
            schema_name='acme_test'))})
        rendered = Template('{{ sandbox_secret }}|{{ request.tenant.schema_name }}').render(context)
        self.assertEqual(rendered, SECRET + '|acme_test')

    def test_extends_and_include_see_the_reduced_context(self):
        engine = Engine(loaders=[('django.template.loaders.locmem.Loader', {
            'base.html': '<{{ sandbox_secret }}>{% block body %}P{{ product }}{% endblock %}{% include "inc.html" %}',
            'inc.html': '({{ sandbox_secret }}{{ product }})',
        })])
        source = ('{% extends "base.html" %}{% block body %}[{{ product }}|{{ sandbox_secret }}|{{ block.super }}]'
                  '{% endblock %}')
        self.assertEqual(store_render(source, {'product': 'ACME-TEST', 'sandbox_secret': SECRET}, engine=engine),
                         '<>[ACME-TEST||PACME-TEST](ACME-TEST)')

    def test_platform_page_including_a_store_template_keeps_its_own_context(self):
        engine = Engine()
        engine.template_loaders = [StoreAwareLocMem(engine, {
            'page.html': '{{ sandbox_secret }}|{% include "store/part.html" %}|{{ sandbox_secret }}',
            'store/part.html': '[{{ sandbox_secret }}{{ product }}]',
        })]
        context = Context({'sandbox_secret': 'ACME-TEST-PLATFORM', 'product': 'ACME-TEST'})
        depth = len(context.dicts)
        self.assertEqual(engine.get_template('page.html').render(context),
                         'ACME-TEST-PLATFORM|[ACME-TEST]|ACME-TEST-PLATFORM')
        self.assertEqual(len(context.dicts), depth)


class StoreAwareLocMem(LocMemLoader):
    """Builds templates under store/ as store-tier ones, like ThemeTemplateLoader does for a store theme."""

    def get_template(self, template_name, skip=None):
        template = super().get_template(template_name, skip)
        if template_name.startswith('store/'):
            return StoreTierTemplate(template.source, template.origin, template_name, self.engine)
        return template


STORE_LIBRARY_FIXTURES = {
    'i18n': ('{% load i18n %}{% translate product.i18n_a %}{% blocktranslate with t=product.i18n_b %}{{ t }}'
             '{% endblocktranslate %}{% get_language_info for product.i18n_c as info %}'
             '{{ product.i18n_d|language_name }}'),
    'l10n': '{% load l10n %}{% localize on %}{{ product.l10n_a|localize }}{% endlocalize %}',
    'static': '{% load static %}{% static product.static_a %}{% static product.static_b as url %}',
    'theme_tags': '{% load theme_tags %}{% theme_static product.theme_a %}',
    'menu_tags': '{% load menu_tags %}{% menu_tree as menu %}{{ menu|menu_rows:product.menu_a }}',
    'banner_tags': '{% load banner_tags %}{% render_banner product.banner_a %}',
    'category_tags': ('{% load category_tags %}{% category_tree depth=product.category_a '
                      'parent=product.category_b as tree %}'),
    'currency_filters': '{% load currency_filters %}{{ product.currency_a|currency:product.currency_b }}',
    'image_tags': ('{% load image_tags %}{% oscar_thumbnail product.image_a product.image_b crop=product.image_c '
                   'as thumb %}{% image "acme-test.jpg" width=product.image_d %}'),
    'product_tags': '{% load product_tags %}{% render_product product.product_a %}',
    'purchase_info_tags': ('{% load purchase_info_tags %}{% purchase_info_for_product request product.purchase_a '
                           'as session %}'),
    'basket_tags': '{% load basket_tags %}{% basket_form request product.basket_a as form %}',
    'display_tags': ('{% load display_tags %}{% get_parameters product.display_a %}{% iffeature "reviews" %}'
                     '{{ product.display_b }}{% endiffeature %}'),
    'string_filters': '{% load string_filters %}{{ product.string_a|split:product.string_b }}',
}

BUILTIN_FIXTURE = (
    '{% if product.if_a and not product.if_b %}{{ product.if_c }}{% elif product.if_d %}{% endif %}'
    '{% for x in product.for_a %}{{ x|default:product.filter_a }}{% empty %}{{ product.for_b }}{% endfor %}'
    '{% with w=product.with_a %}{{ w }}{% endwith %}'
    '{% include "acme_test/missing.html" with i=product.include_a %}'
    '{% cycle product.cycle_a product.cycle_b as c silent %}'
    '{% url "acme-test" product.url_a k=product.url_b as u %}'
    '{% firstof product.firstof_a "z" %}'
    '{% widthratio product.width_a product.width_b 100 %}'
    '{% ifchanged product.ifchanged_a %}{% endifchanged %}'
    '{% regroup product.regroup_a by key as groups %}'
    '{% filter lower %}{{ product.filterblock_a }}{% endfilter %}'
)


def compiled_variables(source):
    template = StoreTierTemplate(source, engine=django_engine())
    return [v for v in iter_variables(template.nodelist) if v.lookups is not None]


class IterVariablesTests(SimpleTestCase):
    def assert_all_found_and_safe(self, source, also=()):
        variables = compiled_variables(source)
        found = {v.var for v in variables}
        expected = set(re.findall(r'\bproduct\.\w+', source)) | set(also)
        self.assertEqual(expected - found, set(), 'variables missed by iter_variables')
        self.assertTrue(all(isinstance(v, SafeVariable) for v in variables))

    def test_builtin_tags_and_filter_arguments(self):
        self.assert_all_found_and_safe(BUILTIN_FIXTURE, also={'groups.key'})

    def test_every_store_tag_library_has_a_fixture(self):
        self.assertEqual(set(STORE_LIBRARY_FIXTURES), set(settings.THEME_STORE_ALLOWED_TAG_LIBRARIES))

    def test_tags_from_every_store_library(self):
        for library in sorted(settings.THEME_STORE_ALLOWED_TAG_LIBRARIES):
            with self.subTest(library=library):
                self.assert_all_found_and_safe(STORE_LIBRARY_FIXTURES[library])

    def test_deeply_nested_tags_are_guarded(self):
        """However deep the nesting, every variable and {{ }} is guarded: nesting must never switch the guard off
        (it used to stop at an object depth of 12: three nested {% if %} were enough)."""
        for opening, closing in (('{% if product %}', '{% endif %}'), ('{% for p in product.rows %}', '{% endfor %}'),
                                 ('{% with p=product %}', '{% endwith %}'), ('{% spaceless %}', '{% endspaceless %}'),
                                 ('{% if product %}{% else %}', '{% endif %}')):
            for depth in (3, 8, 40):
                source = opening * depth + '{{ product.password }}{{ product.title }}' + closing * depth
                with self.subTest(opening=opening, depth=depth):
                    template = StoreTierTemplate(source, engine=django_engine())
                    nodes = template.nodelist.get_nodes_by_type(VariableNode)
                    self.assertTrue(nodes)
                    self.assertTrue(all(type(node) is safe_template.SafeVariableNode for node in nodes))
                    self.assertTrue(all(isinstance(v, SafeVariable) for v in iter_variables(template.nodelist)))
                    product = SimpleNamespace(password=SECRET, title='ACME-TEST', rows=[1])
                    rendered = template.render(Context({'product': product}))
                    self.assertNotIn(SECRET, rendered)


class LoggingTests(ClearLogOnceMixin, SimpleTestCase):
    def test_refusal_logged_once_per_template_and_variable(self):
        source = '{{ request.tenant }}{{ request.session }}'
        context = {'request': SimpleNamespace(tenant='x', session='y')}
        with self.assertLogs('primzel.themes', 'WARNING') as logs:
            for _ in range(3):
                store_render(source, context)
        self.assertEqual(len(logs.records), 2)
        self.assertNotIn('x', ' '.join(r.getMessage() for r in logs.records).replace('request', ''))


class SettingsTests(SimpleTestCase):
    def test_shared_only_labels_cover_every_shared_only_app(self):
        def module_name(entry):
            try:
                target = import_string(entry)
            except ImportError:
                return entry
            return target.name if isinstance(target, type) else entry

        tenant_names = {module_name(entry) for entry in settings.TENANT_APPS}
        shared_only = {module_name(entry) for entry in settings.SHARED_APPS} - tenant_names
        labels = {config.label for config in apps.get_app_configs() if config.name in shared_only}
        self.assertEqual(len(labels), len(shared_only))
        self.assertEqual(labels - settings.THEME_SHARED_ONLY_APP_LABELS, set())

    def test_store_libraries_are_a_subset_of_theme_libraries(self):
        self.assertLessEqual(settings.THEME_STORE_ALLOWED_TAG_LIBRARIES, settings.THEME_ALLOWED_TAG_LIBRARIES)

    def test_theme_loader_is_never_cached(self):
        loaders = settings.TEMPLATES[0]['OPTIONS']['loaders']
        self.assertEqual(loaders[0], 'apps.themes.loader.ThemeTemplateLoader')
        self.assertFalse(any(isinstance(entry, (tuple, list)) for entry in loaders))


class LoaderTierTests(ClearLogOnceMixin, TenantTestCase):
    """A store-tier install needs the store signing key (Task 5), so the active theme and its cached folder are
    patched here: an unsaved store-tier ThemeVersion and a temporary templates folder."""

    def setUp(self):
        super().setUp()
        self.folder = Path(tempfile.mkdtemp(prefix='acme-test-guard-'))
        (self.folder / 'templates/theme/acme_test').mkdir(parents=True)
        (self.folder / 'templates/theme/acme_test/guard.html').write_text(
            '[{{ sandbox_secret }}|{{ request.tenant.schema_name }}|{{ product }}]')
        cache = SimpleNamespace(ensure=lambda version: self.folder)
        self.cache_patch = mock.patch('apps.themes.loader.get_cache', return_value=cache)
        self.cache_patch.start()
        self.addCleanup(self.cache_patch.stop)

    def activate(self, tier):
        patcher = mock.patch('apps.themes.loader.active_theme', return_value=unsaved_version(tier=tier))
        active = patcher.start()
        self.addCleanup(patcher.stop)
        return active

    def context(self):
        return {'sandbox_secret': SECRET, 'request': SimpleNamespace(tenant=self.tenant), 'product': 'ACME-TEST'}

    def test_store_theme_templates_are_guarded(self):
        active = self.activate('store')
        template = get_template('theme/acme_test/guard.html')
        self.assertIsInstance(template.template, StoreTierTemplate)
        self.assertEqual(active.call_count, 1)
        self.assertEqual(render_to_string('theme/acme_test/guard.html', self.context()), '[||ACME-TEST]')

    def test_platform_templates_stay_plain_under_a_store_theme(self):
        self.activate('store')
        template = get_template('registration/logged_out.html')
        self.assertIs(type(template.template), Template)

    def test_platform_and_partner_themes_are_unaffected(self):
        for tier in ('platform', 'partner'):
            with self.subTest(tier=tier):
                self.activate(tier)
                self.assertIs(type(get_template('theme/acme_test/guard.html').template), Template)
                self.assertEqual(render_to_string('theme/acme_test/guard.html', self.context()),
                                 f'[{SECRET}|{self.tenant.schema_name}|ACME-TEST]')

    def test_unknown_tier_fails_closed(self):
        self.activate('acme-test-unknown')
        self.assertIsInstance(get_template('theme/acme_test/guard.html').template, StoreTierTemplate)


class OpaqueRows:
    """An indexable, iterable object that is not a list, tuple, Sequence or Mapping: the container walk can't see
    inside it, so only the filter barrier stops a filter from unwrapping what it holds."""

    def __init__(self, *items):
        self._items = list(items)

    def __getitem__(self, index):
        return self._items[index]

    def __iter__(self):
        return iter(self._items)

    def __len__(self):
        return len(self._items)


class FilterBarrierTests(ClearLogOnceMixin, TenantTestCase):
    """Fix round 1: filters may not unwrap shared objects, and nested containers are checked recursively."""

    def assert_no_tenant(self, rendered):
        self.assertNotIn(self.tenant.schema_name, rendered)
        self.assertNotIn(self.tenant.name, rendered)
        self.assertNotIn('Tenant', rendered)

    def test_filters_that_unwrap_a_shared_object_render_empty(self):
        product = SimpleNamespace(rows=OpaqueRows(self.tenant), nested=OpaqueRows(OpaqueRows(self.tenant)),
                                  title='ACME-TEST')
        for source in ('{{ product.rows|first }}', '{{ product.rows|last }}', '{{ product.nested|first|first }}', '{{ product.rows|slice:":1" }}',
                       '{% with t=product.rows|first %}{{ t }}{% endwith %}',
                       '{% if product.rows|first %}leak{% endif %}'):
            with self.subTest(source=source):
                self.assertEqual(store_render(source, {'product': product}), '')
        self.assertEqual(store_render('{{ product.title|first }}', {'product': product}), 'A')

    def test_nested_containers_of_shared_objects_render_empty(self):
        from django.core.paginator import Paginator
        page = Paginator([self.tenant], 10).page(1)
        product = SimpleNamespace(gen=[[self.tenant]], meta={'a': {'t': self.tenant}},
                                  pairs=((('x', self.tenant),),), page=page, title='ACME-TEST')
        for source in ('{{ product.gen|first|first }}', '{{ product.gen }}', '{{ product.meta }}',
                       '{{ product.meta.a }}', '{{ product.meta.a.t.name }}', '{{ product.pairs }}',
                       '{{ product.page }}', '{{ product.page|first }}', '{{ product.page.object_list }}',
                       '{% for t in product.page %}{{ t }}{% endfor %}', '{{ product.gen|join:"," }}',
                       '{{ product.meta.values|join:"," }}', '{{ product.meta|pprint }}',
                       '{{ product.meta|stringformat:"r" }}', '{{ product.pairs|last|last }}'):
            with self.subTest(source=source):
                self.assert_no_tenant(store_render(source, {'product': product}))
        self.assertEqual(store_render('{{ product.title|lower }}', {'product': product}), 'acme-test')

    def test_shared_objects_in_allowed_roots_are_hidden_even_when_nested(self):
        self.assertEqual(store_render('{{ product }}|{{ product|first }}', {'product': [[self.tenant]]}), '|')

    def test_include_with_a_filtered_value_does_not_pass_the_object(self):
        engine = Engine(loaders=[('django.template.loaders.locmem.Loader', {
            'inc.html': '[{{ x }}|{{ x.name }}|{{ x.schema_name }}]'})])
        product = SimpleNamespace(rows=OpaqueRows(self.tenant))
        rendered = store_render('{% include "inc.html" with x=product.rows|first %}', {'product': product},
                                engine=engine)
        self.assertEqual(rendered, '[||]')

    def test_tag_arguments_do_not_receive_unwrapped_shared_objects(self):
        engine = Engine(loaders=[('django.template.loaders.locmem.Loader', {
            'inc.html': '{{ x }}'})])
        product = SimpleNamespace(rows=OpaqueRows(self.tenant))
        rendered = store_render('{% firstof product.rows|first "none" %}', {'product': product}, engine=engine)
        self.assertEqual(rendered, 'none')

    def test_filter_refusal_is_logged_once(self):
        product = SimpleNamespace(rows=OpaqueRows(self.tenant))
        with self.assertLogs('primzel.themes', 'WARNING') as logs:
            for _ in range(3):
                store_render('{{ product.rows|first }}', {'product': product})
        self.assertEqual(len(logs.records), 1)

    def test_very_large_containers_fail_closed(self):
        big = list(range(safe_template._HOLDS_SHARED_BUDGET + 1))
        self.assertEqual(store_render('{{ product|length }}', {'product': big}), '0')
        self.assertEqual(store_render('{{ product|length }}', {'product': big[:100]}), '100')


class StoreContextRootsTests(ClearLogOnceMixin, SimpleTestCase):
    def test_view_is_not_an_allowed_root(self):
        view = SimpleNamespace(get_context_data=lambda: {'sandbox_secret': SECRET},
                               get_queryset=lambda: SECRET, get_object=lambda: SECRET)
        source = '[{{ view.get_context_data }}|{{ view.get_context_data.sandbox_secret }}|{{ view.get_object }}]'
        self.assertEqual(store_render(source, {'view': view}), '[||]')
        self.assertNotIn('view', settings.THEME_STORE_CONTEXT_ROOTS)

    def test_roots_match_the_real_store_context(self):
        roots = settings.THEME_STORE_CONTEXT_ROOTS
        for name in ('setting', 'footer', 'payment_methods', 'homepage_url', 'search_form', 'summary'):
            self.assertIn(name, roots)
        for name in ('view', 'store_settings', 'menus', 'banners', 'perms'):
            self.assertNotIn(name, roots)

    def test_payment_method_secrets_never_render(self):
        methods = [SimpleNamespace(title='ACME-TEST Pay', secret_key=SECRET, signing_secret_key=SECRET,
                                   publishable_key='pk_acme_test')]
        source = ('{% for m in payment_methods %}{{ m.title }}|{{ m.secret_key }}|{{ m.signing_secret_key }}'
                  '{% endfor %}')
        self.assertEqual(store_render(source, {'payment_methods': methods}), 'ACME-TEST Pay||')


class LoaderQueryTests(LoaderTierTests):
    def test_store_tier_adds_no_queries(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        self.activate('platform')
        with CaptureQueriesContext(connection) as platform_queries:
            render_to_string('theme/acme_test/guard.html', self.context())
        self.activate('store')
        with self.assertNumQueries(len(platform_queries)):
            render_to_string('theme/acme_test/guard.html', self.context())


PAYMENT_SECRET = 'sk_test_ACME-TEST-0000'
PAYMENT_SIGNING = 'whsec_test_ACME-TEST-0000'


class QuerysetAndPaymentLeakTests(ClearLogOnceMixin, TenantTestCase):
    """Fix round 2: querysets only allow all/count/exists/first/last, store templates never get PaymentMethod
    objects, and dict keys are walked. Uses a real PaymentMethod row so the secret leak is proven closed."""

    def setUp(self):
        super().setUp()
        from apps.payment.models import PaymentMethod
        from primzel.payment_gateways.models import AvailablePaymentGateway
        gateway, _ = AvailablePaymentGateway.objects.get_or_create(
            slug='acme-test-gateway', defaults={'name': 'ACME-TEST Gateway', 'is_active': True})
        self.method = PaymentMethod.objects.create(
            title='ACME-TEST Pay', payment_gateway=gateway, publishable_key='pk_test_ACME-TEST',
            secret_key=PAYMENT_SECRET, signing_secret_key=PAYMENT_SIGNING, is_active=True)
        self.PaymentMethod = PaymentMethod

    def methods(self):
        # Same shape as apps.checkout.gateways.allowed_payment_methods().
        return self.PaymentMethod.objects.filter(is_active=True).defer('secret_key', 'signing_secret_key')

    def assert_no_secret(self, rendered):
        self.assertNotIn(PAYMENT_SECRET, rendered)
        self.assertNotIn(PAYMENT_SIGNING, rendered)
        self.assertNotIn('enc:v1:', rendered)

    def test_payment_secrets_never_reach_the_page(self):
        for source in ('{{ payment_methods.values }}', '{% for r in payment_methods.values_list %}{{ r }}{% endfor %}',
                       '{{ payment_methods.all.0.secret_key }}', '{{ payment_methods.0.secret_key }}',
                       '{{ payment_methods.0.signing_secret_key }}', '{{ payment_methods.all.values }}',
                       '{{ payment_methods.query }}', '{{ payment_methods.iterator }}'):
            with self.subTest(source=source):
                rendered = store_render(source, {'payment_methods': self.methods()})
                self.assert_no_secret(rendered)
                self.assertEqual(rendered, '')
        for source in ('{{ payment_methods }}', '{{ payment_methods|first }}',
                       '{% for m in payment_methods %}{{ m }}{% endfor %}'):
            with self.subTest(source=source):
                self.assert_no_secret(store_render(source, {'payment_methods': self.methods()}))

    def test_payment_methods_are_a_projection(self):
        source = ('{% for m in payment_methods %}{{ m.title }}|{{ m.publishable_key }}|{{ m.payment_gateway.slug }}|'
                  '{{ m.price_currency }}|{{ m.secret_key }}{% endfor %}')
        rendered = store_render(source, {'payment_methods': self.methods()})
        self.assertEqual(rendered, f'ACME-TEST Pay|pk_test_ACME-TEST|acme-test-gateway|{self.method.price_currency}|')
        rows = list(safe_template.project_payment_methods(self.methods()))
        self.assertEqual(set(rows[0]), set(safe_template.PAYMENT_METHOD_FIELDS) | {'payment_gateway'})
        self.assertNotIn('secret_key', rows[0])
        self.assertEqual(rows[0]['payment_gateway'], {'slug': 'acme-test-gateway'})
        # Idempotent: a nested store template projects the projection again.
        self.assertEqual(list(safe_template.project_payment_methods(rows)), rows)

    def test_unused_payment_methods_add_no_queries(self):
        with self.assertNumQueries(0):
            store_render('{{ product }}', {'payment_methods': self.methods(), 'product': 'ACME-TEST'})

    def test_nested_store_render_does_not_force_the_outer_projection(self):
        """{% render_product %} renders the product card with the outer context flattened, so a nested store render
        receives the outer render's lazy projection. Checking it must not evaluate it (a shopper query)."""
        from django.utils.functional import SimpleLazyObject
        outer = SimpleLazyObject(lambda: safe_template.project_payment_methods(self.methods()))
        with self.assertNumQueries(0):
            store_render('{{ product }}', {'payment_methods': outer, 'product': 'ACME-TEST'})
        rendered = store_render('{% for m in payment_methods %}{{ m.title }}|{{ m.secret_key }}{% endfor %}',
                                {'payment_methods': outer})
        self.assertEqual(rendered, 'ACME-TEST Pay|')

    def test_queryset_lookups_are_allow_listed(self):
        # A catalogue queryset: PaymentMethod rows are not on the model traversal allow-list at all.
        from apps.dashboard.configurable_menu.tests.utils import Product, make_product
        products = Product.objects.filter(pk=make_product('ACME-TEST Pay').pk)
        allowed = ('{{ products.count }}|{{ products.first.title }}|{{ products.last.title }}|{{ products.exists }}|'
                   '{{ products.all|length }}|{{ products.0.title }}|{% for p in products.all %}{{ p.title }}'
                   '{% endfor %}')
        self.assertEqual(store_render(allowed, {'products': products}),
                         '1|ACME-TEST Pay|ACME-TEST Pay|True|1|ACME-TEST Pay|ACME-TEST Pay')
        self.assertEqual(store_render('{{ products.0.title }}',
                                      {'products': self.PaymentMethod.objects.filter(pk=self.method.pk)}), '')
        for name in ('values', 'values_list', 'query', 'raw', 'extra', 'iterator', 'in_bulk', 'get', 'filter',
                     'update', 'delete', 'model', 'db', 'none', 'select_for_update', 'explain', 'using'):
            with self.subTest(name=name):
                self.assertEqual(store_render('{{ products.%s }}' % name, {'products': products}), '')
        self.assertTrue(products.exists())

    def test_values_querysets_are_refused_however_they_arrive(self):
        rows = self.PaymentMethod.objects.values('title', 'secret_key')
        for source in ('{{ products }}', '{{ products|first }}', '{% for r in products %}{{ r }}{% endfor %}',
                       '{{ product.rows }}', '{{ product.rows|first }}'):
            with self.subTest(source=source):
                rendered = store_render(source, {'products': rows, 'product': SimpleNamespace(rows=rows)})
                self.assertEqual(rendered, '')

    def test_related_manager_values_do_not_dump_password_hashes(self):
        from django.contrib.auth import get_user_model
        from django.contrib.auth.models import Group
        user = get_user_model().objects.create_user('acme-test-user', 'acme-test@example.test', 'acme-test-pass')
        group = Group.objects.create(name='ACME-TEST group')
        user.groups.add(group)
        for source in ('{{ user.groups.first.user_set.values }}', '{{ user.groups.all.0.user_set.values_list }}',
                       '{{ user.groups.first.user_set.all.0.password }}', '{{ user.groups.values }}'):
            with self.subTest(source=source):
                rendered = store_render(source, {'user': user})
                self.assertEqual(rendered, '')
                self.assertNotIn(user.password, rendered)

    def test_dict_keys_are_checked(self):
        product = {self.tenant: 1}
        for source in ('{{ product }}', '{{ product.keys }}', '{{ product.items }}', '{{ product|first }}'):
            with self.subTest(source=source):
                rendered = store_render(source, {'product': product})
                self.assertNotIn(self.tenant.schema_name, rendered)
                self.assertNotIn('Tenant', rendered)
        wrapped = SimpleNamespace(by_tenant={self.tenant: 1})
        self.assertEqual(store_render('{{ product.by_tenant }}|{{ product.by_tenant.keys }}', {'product': wrapped}),
                         '|')


class UserRows(ClearLogOnceMixin, TenantTestCase):
    """Fix round 3: a store template sees only the logged-in shopper's own basic details. Other users: first name
    and authentication flags only. Real rows: a second user in a group and an Oscar review by that user."""

    def setUp(self):
        super().setUp()
        from django.contrib.auth import get_user_model
        from django.contrib.auth.models import Group
        from oscar.core.loading import get_model
        User = get_user_model()
        self.me = User.objects.create_user('acme-test-me', 'acme-test-me@example.test', 'acme-test-pass',
                                           first_name='Ada', last_name='ACME-TEST')
        self.other = User.objects.create_user('acme-test-other', 'acme-test-other@example.test', 'acme-test-pass',
                                              first_name='Bo', last_name='ACME-OTHER')
        group = Group.objects.create(name='ACME-TEST shoppers')
        self.me.groups.add(group)
        self.other.groups.add(group)
        ProductClass = get_model('catalogue', 'ProductClass')
        Product = get_model('catalogue', 'Product')
        ProductReview = get_model('reviews', 'ProductReview')
        product_class = ProductClass.objects.create(name='ACME-TEST Class')
        self.product = Product.objects.create(title='ACME-TEST Product', product_class=product_class)
        ProductReview.objects.create(product=self.product, user=self.other, score=5, title='ACME-TEST review',
                                     body='ACME-TEST body', status=ProductReview.APPROVED)

    def context(self, user=None):
        from django.utils.functional import SimpleLazyObject
        user = self.me if user is None else user
        lazy = SimpleLazyObject(lambda: user)
        self.request = SimpleNamespace(user=lazy, GET={})
        return {'user': lazy, 'request': self.request, 'product': self.product}

    def render(self, source, user=None, engine=None, extra=None):
        values = self.context(user)
        values.update(extra or {})
        return request_render(source, values, self.request, engine=engine)



class UserLookupTests(UserRows):
    """Fix round 3 rules over the rows above."""

    def test_other_users_details_never_render(self):
        for source in ('{{ user.groups.first.user_set.all.0.email }}',
                       '{{ request.user.groups.first.user_set.all.0.email }}',
                       '{% for r in product.reviews.all %}{{ r.user.email }}{% endfor %}',
                       '{% for r in product.reviews.all %}{{ r.user.username }}|{{ r.user.last_name }}|'
                       '{{ r.user.get_full_name }}{% endfor %}',
                       '{% for r in product.reviews.all %}{{ r.user }}{% endfor %}',
                       '{% for r in product.reviews.all %}{% with u=r.user %}{{ u.email }}{% endwith %}{% endfor %}',
                       '{{ user.groups }}', '{{ user.user_set }}', '{{ user.addresses.all }}', '{{ user.orders }}',
                       '{{ user.reviews.all }}', '{{ user.user_permissions.all }}', '{{ user.last_login }}',
                       '{{ user.date_joined }}', '{{ user.is_superuser }}'):
            with self.subTest(source=source):
                rendered = self.render(source)
                self.assertNotIn('acme-test-other', rendered)
                self.assertNotIn('ACME-OTHER', rendered)
                self.assertEqual(rendered.strip('|'), '')

    def test_the_shopper_sees_their_own_details(self):
        self.assertEqual(self.render('{{ user.email }}|{{ request.user.email }}|{{ user.username }}|'
                                     '{{ user.get_full_name }}|{{ user.last_name }}|{{ user.first_name }}|'
                                     '{{ user.is_authenticated }}|{{ user }}'),
                         'acme-test-me@example.test|acme-test-me@example.test|acme-test-me|Ada ACME-TEST|ACME-TEST|'
                         'Ada|True|acme-test-me')

    def test_review_users_are_unreachable(self):
        # Fix round 13b-1: `user` is not on the ProductReview traversal allow-list (it was first name only before).
        rendered = self.render('{% for r in product.reviews.all %}{{ r.user.first_name }}|{{ r.user.email }}|'
                               '{{ r.user.get_short_name }}|{{ r.user.is_authenticated }}{% endfor %}')
        self.assertEqual(rendered, '|||')

    def test_anonymous_user(self):
        from django.contrib.auth.models import AnonymousUser
        self.assertEqual(self.render('{{ user.is_authenticated }}|{{ user.is_anonymous }}|{{ user.email }}|'
                                     '{{ user.username }}', user=AnonymousUser()), 'False|True||')

    def test_is_staff_is_refused(self):
        self.me.is_staff = True
        self.assertEqual(self.render('{{ user.is_staff }}|{% if user.is_staff %}staff{% endif %}'), '|')

    def test_user_set_is_a_denied_name(self):
        self.assertIn('user_set', safe_template.DENIED_NAMES)


class UserBypassTests(UserRows):
    """Fix round 4: text-producing filters and tags, spoofed `request`, and personal-data field names."""

    def setUp(self):
        super().setUp()
        from oscar.core.loading import get_model
        ProductReview = get_model('reviews', 'ProductReview')
        ProductReview.objects.create(product=self.product, user=None, name='ACME-TEST Reviewer',
                                     email='acme-test-reviewer@example.test', score=4, title='ACME-TEST anon',
                                     body='ACME-TEST body', status=ProductReview.APPROVED)

    def assert_no_other(self, rendered):
        self.assertNotIn('acme-test-other', rendered)
        self.assertNotIn('ACME-OTHER', rendered)

    def test_filters_and_tags_never_turn_another_user_into_text(self):
        reviews = '{% for r in product.reviews.all %}{% if r.user %}'
        for body in ('{{ r.user|lower }}', '{{ r.user|slugify }}', '{{ r.user|upper }}', '{{ r.user|stringformat:"s" }}',
                     '{% firstof r.user %}', '{% cycle r.user "x" %}', '{{ "x"|add:r.user }}',
                     '{{ r.user|default:"none" }}', '{% with u=r.user %}{{ u }}{% endwith %}'):
            with self.subTest(body=body):
                self.assert_no_other(self.render(reviews.replace('{% if r.user %}', '') + body + '{% endfor %}'))
        users = [self.other, self.me]
        for source in ('{{ users|join:"," }}', '{{ users|first }}', '{{ users|last|lower }}',
                       '{% regroup product.reviews.all by user as g %}{{ g|join:"," }}'
                       '{% for x in g %}{{ x.grouper }}{% endfor %}'):
            with self.subTest(source=source):
                self.assert_no_other(self.render(source, extra={'users': users}))
        self.assertEqual(self.render('{{ user|lower }}'), 'acme-test-me')

    def test_a_rebound_request_is_not_the_shopper(self):
        engine = Engine()
        engine.template_loaders = [StoreAwareLocMem(engine, {
            'store/inner.html': '[{{ request.user.email }}|{{ request.user.username }}]'})]
        for source in ('{% for r in product.reviews.all %}{% include "store/inner.html" with request=r %}{% endfor %}',
                       '{% for r in product.reviews.all %}{% with request=r %}{% include "store/inner.html" %}'
                       '{% endwith %}{% endfor %}'):
            with self.subTest(source=source):
                rendered = self.render(source, engine=engine)
                self.assert_no_other(rendered)
        self.assertEqual(self.render('{% include "store/inner.html" %}', engine=engine),
                         '[acme-test-me@example.test|acme-test-me]')

    def test_no_real_request_means_no_shopper(self):
        rendered = store_render('{{ user.email }}|{{ request.user.email }}|{{ user.first_name }}',
                                {'user': self.me, 'request': SimpleNamespace(user=self.me)})
        self.assertEqual(rendered, '||Ada')

    def test_personal_fields_only_from_the_shoppers_own_roots(self):
        self.assertEqual(self.render('{% for r in product.reviews.all %}[{{ r.email }}|{{ r.name }}]{% endfor %}'),
                         '[|][|]')
        order = SimpleNamespace(email='acme-test-me@example.test', guest_email='acme-test-guest@example.test',
                                shipping_address=SimpleNamespace(phone_number='+1-555-ACME-TEST',
                                                                 name='Ada ACME-TEST'),
                                user=self.other)
        extra = {'order': order}
        self.assertEqual(self.render('{{ order.email }}|{{ order.guest_email }}|{{ order.shipping_address.phone_number }}|'
                                     '{{ order.shipping_address.name }}', extra=extra),
                         'acme-test-me@example.test|acme-test-guest@example.test|+1-555-ACME-TEST|Ada ACME-TEST')
        self.assertEqual(self.render('{% with o=order %}{{ o.email }}|{{ o.shipping_address.phone_number }}'
                                     '{% endwith %}', extra=extra), '|')
        # The user allow-list still applies under a trusted root.
        self.assertEqual(self.render('{{ order.user.email }}|{{ order.user.first_name }}', extra=extra), '|Bo')
        # A rebound trusted name is not trusted.
        self.assertEqual(self.render('{% for r in product.reviews.all %}{% with order=r %}{{ order.email }}'
                                     '{% endwith %}{% endfor %}'), '')

    def test_catalogue_names_and_form_fields_still_render(self):
        from django import forms
        from apps.dashboard.configurable_menu.tests.utils import make_category

        class AcmeTestForm(forms.Form):
            email = forms.EmailField()
            name = forms.CharField()

        category = make_category('ACME-TEST Category')
        extra = {'category': category, 'form': AcmeTestForm(),
                 'products': [SimpleNamespace(name='ACME-TEST not catalogue')]}
        self.assertEqual(self.render('{{ category.name }}|{{ product.product_class.name }}|'
                                     '{% for f in form %}{{ f.name }};{% endfor %}|{{ form.email.name }}|'
                                     '{% for p in products %}{{ p.name }}{% endfor %}', extra=extra),
                         'ACME-TEST Category|ACME-TEST Class|email;name;|email|')


class OwnedTrustTests(UserRows):
    """Fix round 5: trust from a shopper root covers only the root and owned objects one owned-attribute step away;
    any manager, queryset, index, catalogue or review step drops it for the rest of the chain."""

    def setUp(self):
        super().setUp()
        from oscar.core.loading import get_model
        ProductReview = get_model('reviews', 'ProductReview')
        Basket = get_model('basket', 'Basket')
        Line = get_model('basket', 'Line')
        ShippingAddress = get_model('order', 'ShippingAddress')
        ProductReview.objects.filter(product=self.product).delete()
        ProductReview.objects.create(product=self.product, user=None, name='ACME-TEST Reviewer',
                                     email='acme-test-reviewer@example.test', score=4, title='ACME-TEST anon',
                                     body='ACME-TEST body', status=ProductReview.APPROVED)
        self.basket = Basket.objects.create(owner=self.me)
        from decimal import Decimal
        partner = get_model('partner', 'Partner').objects.create(name='ACME-TEST Partner')
        stockrecord = get_model('partner', 'StockRecord').objects.create(
            product=self.product, partner=partner, partner_sku='ACME-TEST-SKU-001', price=Decimal('1.00'),
            num_in_stock=5)
        Line.objects.create(basket=self.basket, product=self.product, stockrecord=stockrecord, quantity=1,
                            line_reference='acme-test-line')
        self.address = ShippingAddress(first_name='Ada', last_name='ACME-TEST', line1='1 ACME-TEST Street',
                                       line4='ACME-TEST City', postcode='AC1 1ME', phone_number='+12025550123')
        self.order = SimpleNamespace(email='acme-test-me@example.test', user=self.me, shipping_address=self.address,
                                     lines=[SimpleNamespace(product=self.product)])

    def render_owned(self, source, with_request=True):
        extra = {'basket': self.basket, 'order': self.order}
        if with_request:
            values = self.context()
            self.request.basket = self.basket
            values.update(extra)
            return request_render(source, values, self.request)
        return store_render(source, dict(extra, product=self.product))

    def assert_no_reviewer(self, rendered):
        self.assertNotIn('acme-test-reviewer', rendered)
        self.assertNotIn('ACME-TEST Reviewer', rendered)

    def test_trust_does_not_flow_through_lines_products_or_reviews(self):
        for source in ('{{ request.basket.lines.first.product.reviews.first.email }}',
                       '{{ request.basket.lines.first.product.reviews.first.name }}',
                       '{{ basket.lines.first.product.reviews.first.email }}',
                       '{{ basket.lines.all.0.product.reviews.all.0.name }}',
                       '{{ order.lines.0.product.reviews.first.email }}',
                       '{{ order.lines.0.product.reviews.first.name }}'):
            for with_request in (True, False):
                with self.subTest(source=source, with_request=with_request):
                    rendered = self.render_owned(source, with_request)
                    self.assert_no_reviewer(rendered)
                    self.assertEqual(rendered, '')

    def test_owned_objects_still_render(self):
        rendered = self.render_owned('{{ order.shipping_address.line1 }}|{{ order.shipping_address.postcode }}|'
                                     '{{ order.shipping_address.first_name }}|{{ order.email }}|'
                                     '{{ basket.owner.email }}|{{ request.basket.owner.email }}|{{ user.email }}|'
                                     '{{ order.lines.0.product.title }}|{{ basket.lines.first.product.title }}')
        self.assertEqual(rendered, '1 ACME-TEST Street|AC1 1ME|Ada|acme-test-me@example.test|'
                                   'acme-test-me@example.test|acme-test-me@example.test|acme-test-me@example.test|'
                                   'ACME-TEST Product|ACME-TEST Product')
        self.assertIn('2025550123', self.render_owned('{{ order.shipping_address.phone_number }}'))
        self.assertEqual(self.render_owned('{{ order.email }}|{{ order.shipping_address.line1 }}', with_request=False),
                         'acme-test-me@example.test|1 ACME-TEST Street')

    def test_addresses_off_the_owned_path_render_empty(self):
        product = SimpleNamespace(something=SimpleNamespace(shipping_address=self.address), title='ACME-TEST')
        rendered = store_render('{{ product.something.shipping_address.line1 }}|'
                                '{{ product.something.shipping_address.first_name }}|'
                                '{{ product.something.shipping_address.postcode }}|'
                                '{{ product.something.shipping_address.summary }}|'
                                '{{ product.something.shipping_address.phone_number }}|{{ product.title }}',
                                {'product': product})
        self.assertEqual(rendered, '|||||ACME-TEST')

    def test_address_fields_are_personal(self):
        for name in ('line1', 'line2', 'line3', 'line4', 'postcode', 'state', 'phone_number'):
            self.assertIn(name, safe_template.PERSONAL_DATA_FIELDS)

"""Task 14 fix round 2: values that lie about their class, and str subclasses, take the guard's per-object path.

The render guard decides most values by their class (per-class caches). A class whose instances can report another
class (a `__class__` attribute, or a `__getattribute__` that answers `__class__`) must never be decided by its own
class: isinstance() sees the class it claims, and so must every check. A str subclass with its own __str__/__html__ is
not a plain string. All data is obviously fake (ACME-TEST); rows are unsaved.
"""
from types import SimpleNamespace

from django.contrib.auth.models import AnonymousUser
from django.template import Context
from django.test import SimpleTestCase
from django.utils.safestring import SafeString, mark_safe
from django.utils.translation import gettext_lazy
from oscar.core.loading import get_model

from apps.themes import safe_template
from apps.themes.safe_template import StoreTierTemplate
from apps.themes.tests.test_safe_template import django_engine

SECRET = 'ACME-TEST-SECRET-VALUE'


class Lying:
    """Forwards every attribute to the wrapped value and answers __class__ with the wrapped value's class, through
    __getattribute__ only (no __class__ in any class dict)."""

    def __init__(self, target):
        object.__setattr__(self, '_target', target)

    def __getattribute__(self, name):
        target = object.__getattribute__(self, '_target')
        return type(target) if name == '__class__' else getattr(target, name)


class EvilStr(str):
    def __str__(self):
        return SECRET

    def __html__(self):
        return SECRET


def render(source, **values):
    request = SimpleNamespace(user=AnonymousUser(), path='/')
    context = Context(dict(request=request, user=request.user, **values))
    context.request = request
    return StoreTierTemplate(source, engine=django_engine()).render(context)


class LyingWrapperTests(SimpleTestCase):
    def setUp(self):
        UserAddress = get_model('address', 'UserAddress')
        User = UserAddress._meta.get_field('user').related_model
        Tenant = get_model('multitenancy', 'Tenant')
        self.address = UserAddress(line1=SECRET, postcode=SECRET, user_id=999999)
        self.tenant = Tenant(schema_name=SECRET, name=SECRET)
        self.user = User(username=SECRET, email=SECRET, first_name='Bo', pk=999998)

    def test_the_wrapper_lies_to_isinstance(self):
        self.assertIsInstance(Lying(self.address), type(self.address))
        self.assertTrue(safe_template._overrides_class(Lying))

    def test_another_users_fields_stay_refused(self):
        rendered = render('{{ product.email }}|{{ product.username }}|{{ product.last_name }}',
                          product=Lying(self.user))
        self.assertNotIn(SECRET, rendered)

    def test_a_foreign_address_stays_refused(self):
        self.assertNotIn(SECRET, render('{{ product.line1 }}{{ product.postcode }}', product=Lying(self.address)))

    def test_a_shared_schema_row_stays_refused(self):
        for source in ('{{ product.name }}', '{{ product }}', '{{ product|default:"" }}', '{{ product.pk }}'):
            with self.subTest(source=source):
                self.assertNotIn(SECRET, render(source, product=Lying(self.tenant)))
        self.assertNotIn(SECRET, render('{{ items.0.name }}{{ items|first }}', items=[Lying(self.tenant)]))

    def test_classes_with_their_own_getattribute_are_decided_per_object(self):
        class Plain:
            pass
        self.assertFalse(safe_template._overrides_class(Plain))
        self.assertFalse(safe_template._overrides_class(str))
        from decimal import Decimal
        self.assertFalse(safe_template._overrides_class(Decimal))  # C slot wrappers cannot lie
        from oscar.apps.catalogue.product_attributes import ProductAttributesContainer
        self.assertTrue(safe_template._overrides_class(ProductAttributesContainer))


class StrSubclassTests(SimpleTestCase):
    def test_a_str_subclass_with_its_own_str_or_html_is_refused(self):
        self.assertNotIn(SECRET, render('{{ product.t }}', product=SimpleNamespace(t=EvilStr('x'))))
        self.assertNotIn(SECRET, render('{{ product.t|upper }}{{ product.t|default:"" }}',
                                        product=SimpleNamespace(t=EvilStr('x'))))
        self.assertNotIn(SECRET, render('{% for t in product.items %}{{ t }}{% endfor %}',
                                        product=SimpleNamespace(items=[EvilStr('x')])))

    def test_plain_safe_and_lazy_strings_still_render(self):
        product = SimpleNamespace(a='ACME-TEST plain', b=mark_safe('<b>ACME</b>'), c=SafeString('ACME-TEST safe'),
                                  d=gettext_lazy('ACME-TEST lazy'))
        self.assertEqual(render('{{ product.a }}|{{ product.b }}|{{ product.c }}|{{ product.d }}', product=product),
                         'ACME-TEST plain|<b>ACME</b>|ACME-TEST safe|ACME-TEST lazy')

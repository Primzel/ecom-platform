# Interactive Menu Editor Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the table-based "Configurable Partner Menu" dashboard pages with an interactive drag-and-drop menu editor. Also fix storefront rendering of the primary menu. Spec: GitHub issue Primzel/ecom-platform#48 (approved).

**Architecture:**
- **Models:** the existing `configurable_menu` app keeps its tables. Menu items stay a treebeard `MP_Node` tree and gain explicit link fields.
- **Service layer:** `services.py` holds all reads and writes (validation, version check, audit logging). Thin JSON views sit on top of it.
- **Editor:** a server-rendered page plus a jQuery script. It uses `jquery-sortable` and `select2`, which Oscar's dashboard layout already loads.
- **Storefront:** a cached `menu_tree` template tag feeds one nav partial, which both the storefront and the editor preview use.

**Tech Stack:** Django 5.2, django-oscar 4.0, django-tenants 3.14, django-treebeard 5.3, Bootstrap 4, jQuery, jquery-sortable 0.9, select2 4.

## Global Constraints

- No new Python or JS dependencies, and no JS build step.
- Menu pages and endpoints are **staff only**. Partner dashboard access must not grant them. Check in the URL config (`permissions_map`) **and** in every view (deny by default).
- Every item lookup is scoped to the menu in the URL: `patner_menu_id=<menu_id>`. An item from another menu returns 404. Move targets from another menu return 400.
- Maximum menu depth is **3**.
- `link_url` accepts only `http://` / `https://` URLs with a host, or a path starting with a single `/`. It rejects `javascript:`, `data:`, `//host`, backslashes, surrounding whitespace and control characters.
- Mutations are `POST` with a CSRF token and a JSON body. Errors come back as `{"errors": {"<field or __all__>": ["message", ...]}}`: 400 for invalid data or moves, 409 for a stale version, 404 for unknown ids.
- The menu version is `PartnerConfigurableMenu.updated_at.isoformat()`. Every item mutation must send the version it last saw and bumps it.
- Audit: one log line per change on logger `primzel.audit`: `menu_audit action=<action> menu_id=<id> item_id=<id or -> user_id=<id> schema=<schema>`. **Never** labels, URLs or other content.
- Storefront cache key: `menus:<connection.schema_name>:primary:<menu.version>`, timeout 15 minutes.
- Synthetic test data must be obviously fake (`ACME-TEST-...`, `example.test`).
- Do not remove the old `category` / `included_categories` fields (that's a follow-up issue).

## How to run things

The app runs in Docker. Code is mounted into the `com.oscar.store` container at `/src/backend`.

```bash
# tests for this app
docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.configurable_menu --noinput
# one test module
docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.configurable_menu.tests.test_models --noinput
# migrations
docker exec -w /src/backend com.oscar.store python3 manage.py makemigrations configurable_menu
docker exec -w /src/backend com.oscar.store python3 manage.py makemigrations --check --dry-run
```

Tests use `apps.dashboard.configurable_menu.tests.utils.TenantTestCase`, a subclass of django-tenants' `TenantTestCase` that fills the project's required tenant fields (`paid_until`, `on_trial`). Import it instead of the django-tenants class in every test module (added during Task 1). Use `django_tenants.test.client.TenantClient(self.tenant)` for HTTP tests.

## File structure

| File | Responsibility |
|---|---|
| `apps/dashboard/configurable_menu/models.py` | Menu and item models, URL validator, link resolution, primary handling |
| `apps/dashboard/configurable_menu/migrations/0009_…`, `0010_…`, `0011_…` | Add fields and ordering / convert data / add the single-primary constraint |
| `apps/dashboard/configurable_menu/forms.py` | `MenuForm`, `MenuItemDataForm` (validation only) |
| `apps/dashboard/configurable_menu/services.py` | Tree serialisation, nav tree, menu and item create/update/move/delete, version check, audit |
| `apps/dashboard/configurable_menu/templatetags/menu_tags.py` | Cached `menu_tree` tag |
| `templates/oscar/partials/configurable_menu_nav.html` | Nav markup for a nav tree (storefront + preview) |
| `templates/localhost_db/templates/oscar/partials/nav_primary.html` | Storefront nav using `menu_tree` |
| `apps/dashboard/configurable_menu/views.py` | Staff-only pages, JSON API, link-target search, preview, legacy redirect |
| `apps/dashboard/configurable_menu/apps.py` | URL patterns, staff-only permissions |
| `apps/dashboard/apps.py` | Mount at `menus/`, legacy redirects |
| `templates/oscar/dashboard/configurable_menu/menu_list.html`, `menu_editor.html`, `menu_preview.html` | Pages |
| `apps/dashboard/configurable_menu/static/configurable_menu/menu-list.js`, `menu-editor.js`, `menu-editor.css` | Front-end behaviour |
| `apps/dashboard/configurable_menu/tests/` | `utils.py`, `test_models.py`, `test_services.py`, `test_menu_tags.py`, `test_views.py` |
| `e_store_primzel/settings/base.py`, `e_store_primzel/settings/logging.py` | Sidebar entry, `primzel.audit` logger |

---

### Task 1: Model link fields, single primary menu, migrations

**Files:**
- Modify: `apps/dashboard/configurable_menu/models.py` (whole file)
- Create: `apps/dashboard/configurable_menu/migrations/0009_menu_item_links.py` (generated), `0010_menu_item_links_data.py`, `0011_single_primary_menu.py` (generated)
- Delete: `apps/dashboard/configurable_menu/tests.py`
- Create: `apps/dashboard/configurable_menu/tests/__init__.py`, `tests/utils.py`, `tests/test_models.py`

**Interfaces:**
- Produces:
  - `validate_menu_url(value: str) -> None` (raises `ValidationError`).
  - `PartnerConfigurableMenu`: `.version -> str`, `.touch() -> None`, `.make_primary() -> None`, `.get_absolute_url()` (reverses `dashboard:configurable_menu:menu-editor`, which Task 4 creates; nothing calls it before then).
  - `PartnerConfigurableMenuItem`:
    - Constants: `LINK_CATEGORY='category'`, `LINK_PRODUCT='product'`, `LINK_PAGE='page'`, `LINK_URL='url'`, `LINK_TYPE_CHOICES`, `TARGET_FIELDS: dict[str, str]`, `MAX_DEPTH = 3`.
    - Fields: `link_type`, `link_category`, `link_product`, `link_page`, `link_url`, `open_in_new_tab`.
    - Methods: `get_link_target()`, `get_link_url() -> str | None`, `get_target_label() -> str`.
  - Test helpers in `tests/utils.py`: `make_menu`, `make_category`, `make_product`, `make_page`, `make_item`, `make_user`.

- [ ] **Step 1: Create the tests package and helpers**

Delete `apps/dashboard/configurable_menu/tests.py`; a module and a package with the same name can't coexist. Then create:

`apps/dashboard/configurable_menu/tests/__init__.py`: empty file.

`apps/dashboard/configurable_menu/tests/utils.py`:
```python
"""Factories for configurable_menu tests. All data is obviously fake (ACME-TEST)."""
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from oscar.core.loading import get_model

Menu = get_model('configurable_menu', 'PartnerConfigurableMenu')
MenuItem = get_model('configurable_menu', 'PartnerConfigurableMenuItem')
Category = get_model('catalogue', 'Category')
Product = get_model('catalogue', 'Product')
ProductClass = get_model('catalogue', 'ProductClass')
FlatPage = get_model('flatpages', 'FlatPage')


def make_menu(title='ACME-TEST Menu', primary=False):
    return Menu.objects.create(title=title, is_primary=primary)


def make_category(name='ACME-TEST Category', parent=None, is_public=True):
    if parent is not None:
        return parent.add_child(name=name, is_public=is_public)
    return Category.add_root(name=name, is_public=is_public)


def make_product(title='ACME-TEST Product', is_public=True):
    product_class, _ = ProductClass.objects.get_or_create(name='ACME-TEST Class')
    return Product.objects.create(product_class=product_class, title=title, is_public=is_public)


def make_page(title='ACME-TEST Page', url='/acme-test-page/'):
    return FlatPage.objects.create(title=title, url=url)


def make_item(menu, name='ACME-TEST Item', parent=None, **fields):
    fields.setdefault('link_type', 'url')
    fields.setdefault('link_url', '/acme-test/')
    if parent is not None:
        return parent.add_child(name=name, patner_menu=menu, **fields)
    return MenuItem.add_root(name=name, patner_menu=menu, **fields)


def make_user(username, staff=False, partner_dashboard=False):
    user = get_user_model().objects.create_user(
        username=username, email='{}@example.test'.format(username), password=None)
    user.is_staff = staff
    user.save()
    if partner_dashboard:
        user.user_permissions.add(
            Permission.objects.get(codename='dashboard_access', content_type__app_label='partner'))
    return user
```

- [ ] **Step 2: Write the failing model tests**

`apps/dashboard/configurable_menu/tests/test_models.py`:
```python
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import SimpleTestCase
from django_tenants.test.cases import TenantTestCase

from apps.dashboard.configurable_menu.models import validate_menu_url
from apps.dashboard.configurable_menu.tests.utils import (Menu, MenuItem, make_category, make_item, make_menu,
                                                          make_page, make_product)


class ValidateMenuUrlTests(SimpleTestCase):
    def test_accepts_http_https_and_site_paths(self):
        for value in ('https://example.test/a?b=1', 'http://example.test', '/sale/', '/'):
            with self.subTest(value=value):
                validate_menu_url(value)

    def test_rejects_unsafe_or_malformed_values(self):
        for value in ('javascript:alert(1)', 'JavaScript:alert(1)', 'data:text/html,x', '//evil.example.test',
                      '/\\evil.example.test', 'ftp://example.test', 'https://', 'sale', '', ' /x', '/x ',
                      '/a\nb'):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                validate_menu_url(value)


class MenuItemLinkTests(TenantTestCase):
    def setUp(self):
        self.menu = make_menu()

    def test_clean_requires_the_target_of_the_link_type(self):
        for link_type, field in MenuItem.TARGET_FIELDS.items():
            item = MenuItem(name='ACME-TEST', patner_menu=self.menu, link_type=link_type)
            with self.subTest(link_type=link_type), self.assertRaises(ValidationError) as ctx:
                item.clean()
            self.assertIn(field, ctx.exception.message_dict)

    def test_clean_rejects_unknown_link_type(self):
        item = MenuItem(name='ACME-TEST', patner_menu=self.menu, link_type='nope')
        with self.assertRaises(ValidationError) as ctx:
            item.clean()
        self.assertIn('link_type', ctx.exception.message_dict)

    def test_save_clears_targets_of_other_link_types(self):
        category = make_category()
        item = make_item(self.menu, link_type='url', link_url='/acme-test/')
        item.link_type = MenuItem.LINK_CATEGORY
        item.link_category = category
        item.save()
        item.refresh_from_db()
        self.assertEqual(item.link_url, '')
        self.assertEqual(item.link_category, category)

    def test_get_link_url_for_each_link_type(self):
        category, product, page = make_category(), make_product(), make_page()
        cases = [
            (dict(link_type='category', link_category=category), category.get_absolute_url()),
            (dict(link_type='product', link_product=product), product.get_absolute_url()),
            (dict(link_type='page', link_page=page), page.get_absolute_url()),
            (dict(link_type='url', link_url='https://example.test/x'), 'https://example.test/x'),
        ]
        for fields, expected in cases:
            with self.subTest(link_type=fields['link_type']):
                self.assertEqual(make_item(self.menu, **fields).get_link_url(), expected)

    def test_get_link_url_is_none_for_missing_hidden_or_unsafe_targets(self):
        hidden_category = make_category(name='ACME-TEST Hidden', is_public=False)
        hidden_product = make_product(is_public=False)
        deleted_page = make_page()
        on_hidden_category = make_item(self.menu, link_type='category', link_category=hidden_category)
        on_hidden_product = make_item(self.menu, link_type='product', link_product=hidden_product)
        on_deleted_page = make_item(self.menu, link_type='page', link_page=deleted_page)
        unsafe = make_item(self.menu)
        MenuItem.objects.filter(pk=unsafe.pk).update(link_url='javascript:alert(1)')
        deleted_page.delete()

        for item in (on_hidden_category, on_hidden_product, on_deleted_page, unsafe):
            item.refresh_from_db()
            with self.subTest(item=item.link_type):
                self.assertIsNone(item.get_link_url())

    def test_get_target_label(self):
        parent = make_category(name='ACME-TEST Clothes')
        child = make_category(name='ACME-TEST Shirts', parent=parent)
        self.assertEqual(make_item(self.menu, link_type='category', link_category=child).get_target_label(),
                         'ACME-TEST Clothes > ACME-TEST Shirts')
        self.assertEqual(make_item(self.menu, link_url='/acme-test/').get_target_label(), '/acme-test/')

    def test_items_are_ordered_by_tree_path(self):
        self.assertEqual(MenuItem._meta.ordering, ['path'])


class PrimaryMenuTests(TenantTestCase):
    def test_make_primary_unsets_other_menus(self):
        first = make_menu(title='ACME-TEST One', primary=True)
        second = make_menu(title='ACME-TEST Two')
        second.make_primary()
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertFalse(first.is_primary)
        self.assertTrue(second.is_primary)

    def test_database_allows_only_one_primary_menu(self):
        make_menu(title='ACME-TEST One', primary=True)
        with self.assertRaises(IntegrityError), transaction.atomic():
            make_menu(title='ACME-TEST Two', primary=True)

    def test_touch_changes_the_version(self):
        menu = make_menu()
        before = menu.version
        menu.touch()
        menu.refresh_from_db()
        self.assertNotEqual(menu.version, before)
```

- [ ] **Step 3: Run the tests to verify they fail**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.configurable_menu.tests.test_models --noinput`
Expected: ERROR, `ImportError: cannot import name 'validate_menu_url'`.

- [ ] **Step 4: Implement the models (without the constraint yet)**

Replace `apps/dashboard/configurable_menu/models.py` with the following. The `Meta.constraints` line stays **commented out** for now; Step 8 adds it.
```python
from urllib.parse import urlparse

from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.db.models import Q
from django.urls import reverse
from django.utils.translation import gettext_lazy as _
from oscar.apps.catalogue.abstract_models import AbstractCategory

URL_ERROR = _('Enter a URL starting with https://, http:// or /.')


def validate_menu_url(value):
    """Allow http(s) URLs with a host, or site paths. Blocks javascript:, data:, //host and similar."""
    if (not value or value != value.strip() or '\\' in value
            or any(ord(char) < 32 or ord(char) == 127 for char in value)):
        raise ValidationError(URL_ERROR, code='invalid_url')
    if value.startswith('/'):
        if value.startswith('//'):
            raise ValidationError(URL_ERROR, code='invalid_url')
        return
    parsed = urlparse(value)
    if parsed.scheme.lower() in ('http', 'https') and parsed.netloc:
        return
    raise ValidationError(URL_ERROR, code='invalid_url')


class PartnerConfigurableMenu(models.Model):
    title = models.CharField(max_length=250)
    is_primary = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    # class Meta:
    #     constraints = [models.UniqueConstraint(fields=['is_primary'], condition=Q(is_primary=True),
    #                                            name='configurable_menu_single_primary')]

    def __str__(self):
        return "{title}{status}".format(title=self.title, status=' (primary)' if self.is_primary else '')

    def get_absolute_url(self):
        return reverse('dashboard:configurable_menu:menu-editor', args=(self.pk,))

    @property
    def version(self):
        """Opaque token the editor sends back to detect concurrent changes."""
        return self.updated_at.isoformat()

    def touch(self):
        self.save(update_fields=['updated_at'])

    def make_primary(self):
        with transaction.atomic():
            # Unset the others first: the database allows only one primary menu.
            type(self).objects.filter(is_primary=True).exclude(pk=self.pk).update(is_primary=False)
            self.is_primary = True
            self.save(update_fields=['is_primary', 'updated_at'])


class PartnerConfigurableMenuItem(AbstractCategory):
    LINK_CATEGORY, LINK_PRODUCT, LINK_PAGE, LINK_URL = 'category', 'product', 'page', 'url'
    LINK_TYPE_CHOICES = (
        (LINK_CATEGORY, _('Category')),
        (LINK_PRODUCT, _('Product')),
        (LINK_PAGE, _('Page')),
        (LINK_URL, _('URL')),
    )
    TARGET_FIELDS = {
        LINK_CATEGORY: 'link_category',
        LINK_PRODUCT: 'link_product',
        LINK_PAGE: 'link_page',
        LINK_URL: 'link_url',
    }
    MAX_DEPTH = 3

    # Legacy fields: no longer used; removal is a separate, confirmed follow-up.
    category = models.ManyToManyField(
        'catalogue.Category', related_name="partner_menu_items",
        blank=True, verbose_name=_("Categories"))
    patner_menu = models.ForeignKey('PartnerConfigurableMenu', related_name='menu', on_delete=models.CASCADE)
    included_categories = models.ManyToManyField(
        'catalogue.Category', related_name='menu_includes', blank=True,
        verbose_name=_("Included Categories"))

    link_type = models.CharField(_('Links to'), max_length=16, choices=LINK_TYPE_CHOICES, default=LINK_CATEGORY)
    link_category = models.ForeignKey('catalogue.Category', null=True, blank=True, on_delete=models.SET_NULL,
                                      related_name='+', verbose_name=_('Category'))
    link_product = models.ForeignKey('catalogue.Product', null=True, blank=True, on_delete=models.SET_NULL,
                                     related_name='+', verbose_name=_('Product'))
    link_page = models.ForeignKey('flatpages.FlatPage', null=True, blank=True, on_delete=models.SET_NULL,
                                  related_name='+', verbose_name=_('Page'))
    link_url = models.CharField(_('URL'), max_length=500, blank=True, validators=[validate_menu_url])
    open_in_new_tab = models.BooleanField(_('Open in new tab'), default=False)

    class Meta:
        abstract = False
        app_label = 'configurable_menu'
        ordering = ['path']
        verbose_name = _("Configurable MenuItem")
        verbose_name_plural = _("Configurable MenuItems")

    def clean(self):
        super().clean()
        field = self.TARGET_FIELDS.get(self.link_type)
        if field is None:
            raise ValidationError({'link_type': _('Choose what this item links to.')})
        value = self.link_url if field == 'link_url' else getattr(self, field + '_id')
        if not value:
            raise ValidationError({field: _('This field is required.')})

    def save(self, *args, **kwargs):
        # Keep only the target of the current link type.
        for link_type, field in self.TARGET_FIELDS.items():
            if link_type != self.link_type:
                setattr(self, field, '' if field == 'link_url' else None)
        super().save(*args, **kwargs)

    def get_link_target(self):
        field = self.TARGET_FIELDS.get(self.link_type)
        return getattr(self, field) if field else None

    def get_link_url(self):
        """The URL customers should go to, or None when the target is missing, hidden or unsafe."""
        if self.link_type == self.LINK_URL:
            try:
                validate_menu_url(self.link_url)
            except ValidationError:
                return None
            return self.link_url
        target = self.get_link_target()
        if target is None:
            return None
        if self.link_type == self.LINK_CATEGORY and not (target.is_public and target.ancestors_are_public):
            return None
        if self.link_type == self.LINK_PRODUCT and not target.is_public:
            return None
        return target.get_absolute_url()

    def get_target_label(self):
        if self.link_type == self.LINK_URL:
            return self.link_url
        target = self.get_link_target()
        if target is None:
            return ''
        if self.link_type == self.LINK_CATEGORY:
            return target.full_name
        if self.link_type == self.LINK_PRODUCT:
            return target.get_title()
        return target.title
```

- [ ] **Step 5: Generate the schema migration**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py makemigrations configurable_menu --name menu_item_links`
Expected: creates `0009_menu_item_links.py`, which adds `link_type`, `link_category`, `link_product`, `link_page`, `link_url` and `open_in_new_tab`, and alters the model options (ordering). It must contain **no** constraint.

- [ ] **Step 6: Write the data migration**

Create `apps/dashboard/configurable_menu/migrations/0010_menu_item_links_data.py`:
```python
from django.db import migrations


def forwards(apps, schema_editor):
    """Existing items link to their first included category; items without one become hidden
    "/" links so nothing broken appears on the storefront. Keep only one primary menu."""
    MenuItem = apps.get_model('configurable_menu', 'PartnerConfigurableMenuItem')
    Menu = apps.get_model('configurable_menu', 'PartnerConfigurableMenu')
    for item in MenuItem.objects.all():
        first = item.included_categories.order_by('path').first()
        if first is not None:
            item.link_type, item.link_category_id, item.link_url = 'category', first.pk, ''
        else:
            item.link_type, item.link_category_id, item.link_url, item.is_public = 'url', None, '/', False
        item.save(update_fields=['link_type', 'link_category', 'link_url', 'is_public'])

    primaries = list(Menu.objects.filter(is_primary=True).order_by('-updated_at', '-pk').values_list('pk', flat=True))
    if len(primaries) > 1:
        Menu.objects.filter(pk__in=primaries[1:]).update(is_primary=False)


class Migration(migrations.Migration):
    dependencies = [
        ('configurable_menu', '0009_menu_item_links'),
    ]

    # Reverse is a no-op: reversing 0009 drops the new fields again.
    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
```

- [ ] **Step 7: Add a data-migration test**

Append to `tests/test_models.py`:
```python
import importlib

from django.apps import apps as django_apps


class DataMigrationTests(TenantTestCase):
    def test_items_link_to_their_first_included_category_or_become_hidden(self):
        migration = importlib.import_module(
            'apps.dashboard.configurable_menu.migrations.0010_menu_item_links_data')
        menu = make_menu()
        category = make_category()
        with_category = make_item(menu, name='ACME-TEST With')
        with_category.included_categories.add(category)
        without = make_item(menu, name='ACME-TEST Without')

        migration.forwards(django_apps, None)

        with_category.refresh_from_db()
        without.refresh_from_db()
        self.assertEqual((with_category.link_type, with_category.link_category), ('category', category))
        self.assertEqual((without.link_type, without.link_url, without.is_public), ('url', '/', False))
```
(The "keep one primary menu" branch can't be exercised in a test: the constraint from Step 8 already exists in the test database. Review that code by reading it.)

- [ ] **Step 8: Add the single-primary constraint and generate its migration**

In `models.py`, uncomment the `class Meta:` block in `PartnerConfigurableMenu`.

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py makemigrations configurable_menu --name single_primary_menu`
Expected: creates `0011_single_primary_menu.py` with one `AddConstraint` that depends on `0010_menu_item_links_data`.

- [ ] **Step 9: Run the tests to verify they pass**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.configurable_menu.tests.test_models --noinput`
Expected: all tests in `test_models` pass.

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py makemigrations --check --dry-run`
Expected: `No changes detected`.

- [ ] **Step 10: Commit**

```bash
git add apps/dashboard/configurable_menu/models.py apps/dashboard/configurable_menu/migrations/ apps/dashboard/configurable_menu/tests/ apps/dashboard/configurable_menu/tests.py
git commit -m "feat(menus): link fields, URL validation and single primary menu (#48)"
```

---

### Task 2: Forms, service layer and audit logging

**Files:**
- Modify: `apps/dashboard/configurable_menu/forms.py` (whole file)
- Create: `apps/dashboard/configurable_menu/services.py`
- Modify: `e_store_primzel/settings/logging.py` (`loggers` dict)
- Create: `apps/dashboard/configurable_menu/tests/test_services.py`

**Interfaces:**
- Consumes (Task 1): `PartnerConfigurableMenu.version/touch/make_primary`, the `PartnerConfigurableMenuItem` constants and methods.
- Produces in `services.py`:
  - Exceptions: `InvalidData(errors: dict[str, list[str]])`, `MoveError(message)`, `StaleMenuError`.
  - `serialize_tree(menu) -> {'version': str, 'items': [node]}`. Each node is `{id, label, link_type, target_id, target_label, link_url, url, visible, new_tab, broken, children}`.
  - `build_nav_tree(menu) -> [{'label', 'url', 'new_tab', 'children'}]`.
  - Menu functions: `create_menu(data, user)`, `update_menu(menu_id, data, user)`, `delete_menu(menu_id, user) -> int`.
  - Item functions: `create_item(menu_id, version, data, user, parent_id=None)`, `update_item(menu_id, item_id, version, data, user)`, `move_item(menu_id, item_id, version, target_id, position, user)`, `delete_item(menu_id, item_id, version, user) -> int`.
  - Positions are `'before'`, `'after'`, `'first-child'` and `'last-child'`. A `target_id` of `None` means the end of the top level.
  - Unknown menu or item ids raise `Menu.DoesNotExist` / `MenuItem.DoesNotExist`.

- [ ] **Step 1: Write the failing service tests**

`apps/dashboard/configurable_menu/tests/test_services.py`:
```python
from django.db import connection
from django_tenants.test.cases import TenantTestCase

from apps.dashboard.configurable_menu import services
from apps.dashboard.configurable_menu.tests.utils import (Menu, MenuItem, make_category, make_item, make_menu,
                                                          make_user)


def item_data(**overrides):
    data = {'name': 'ACME-TEST Item', 'link_type': 'url', 'link_url': '/acme-test/', 'is_public': True,
            'open_in_new_tab': False}
    data.update(overrides)
    return data


class ServiceTestCase(TenantTestCase):
    def setUp(self):
        self.user = make_user('acme-test-staff', staff=True)
        self.menu = make_menu()

    def version(self):
        self.menu.refresh_from_db()
        return self.menu.version

    def labels(self, nodes):
        return [(n['label'], self.labels(n['children'])) if n['children'] else n['label'] for n in nodes]

    def tree(self):
        return self.labels(services.serialize_tree(Menu.objects.get(pk=self.menu.pk))['items'])


class ItemServiceTests(ServiceTestCase):
    def test_create_root_and_child_items_and_bump_version(self):
        before = self.version()
        root = services.create_item(self.menu.pk, before, item_data(name='ACME-TEST A'), self.user)
        services.create_item(self.menu.pk, self.version(), item_data(name='ACME-TEST A1'), self.user, parent_id=root.pk)
        self.assertEqual(self.tree(), [('ACME-TEST A', ['ACME-TEST A1'])])
        self.assertNotEqual(self.version(), before)

    def test_create_rejects_invalid_data(self):
        with self.assertRaises(services.InvalidData) as ctx:
            services.create_item(self.menu.pk, self.version(), item_data(link_url='javascript:alert(1)'), self.user)
        self.assertIn('link_url', ctx.exception.errors)

    def test_create_beyond_max_depth_is_rejected(self):
        level1 = make_item(self.menu)
        level3 = make_item(self.menu, parent=make_item(self.menu, parent=level1))
        with self.assertRaises(services.MoveError):
            services.create_item(self.menu.pk, self.version(), item_data(), self.user, parent_id=level3.pk)

    def test_stale_or_missing_version_is_rejected(self):
        for version in ('2000-01-01T00:00:00+00:00', None):
            with self.subTest(version=version), self.assertRaises(services.StaleMenuError):
                services.create_item(self.menu.pk, version, item_data(), self.user)

    def test_update_item(self):
        item = make_item(self.menu)
        services.update_item(self.menu.pk, item.pk, self.version(), item_data(name='ACME-TEST Renamed',
                                                                              is_public=False), self.user)
        item.refresh_from_db()
        self.assertEqual((item.name, item.is_public), ('ACME-TEST Renamed', False))

    def test_move_positions(self):
        a, b, c = (make_item(self.menu, name='ACME-TEST ' + n) for n in 'ABC')
        services.move_item(self.menu.pk, c.pk, self.version(), a.pk, 'before', self.user)
        self.assertEqual(self.tree(), ['ACME-TEST C', 'ACME-TEST A', 'ACME-TEST B'])
        services.move_item(self.menu.pk, c.pk, self.version(), b.pk, 'after', self.user)
        self.assertEqual(self.tree(), ['ACME-TEST A', 'ACME-TEST B', 'ACME-TEST C'])
        services.move_item(self.menu.pk, a.pk, self.version(), b.pk, 'first-child', self.user)
        self.assertEqual(self.tree(), [('ACME-TEST B', ['ACME-TEST A']), 'ACME-TEST C'])
        services.move_item(self.menu.pk, c.pk, self.version(), b.pk, 'last-child', self.user)
        self.assertEqual(self.tree(), [('ACME-TEST B', ['ACME-TEST A', 'ACME-TEST C'])])
        services.move_item(self.menu.pk, a.pk, self.version(), None, None, self.user)
        self.assertEqual(self.tree(), [('ACME-TEST B', ['ACME-TEST C']), 'ACME-TEST A'])

    def test_move_rejects_other_menu_own_subtree_and_depth(self):
        a = make_item(self.menu, name='ACME-TEST A')
        a1 = make_item(self.menu, name='ACME-TEST A1', parent=a)
        make_item(self.menu, name='ACME-TEST A2', parent=a1)
        b = make_item(self.menu, name='ACME-TEST B')
        b1 = make_item(self.menu, name='ACME-TEST B1', parent=b)
        other = make_item(make_menu(title='ACME-TEST Other'))
        rejected = [
            (a.pk, other.pk, 'after'),        # other menu
            (a.pk, a1.pk, 'last-child'),      # own subtree
            (a.pk, a.pk, 'after'),            # itself
            (a.pk, b1.pk, 'last-child'),      # depth 3 + subtree of 2 levels
            (b.pk, a1.pk, 'last-child'),      # depth 3 + subtree of 1 level
            (b.pk, a.pk, 'sideways'),         # unknown position
        ]
        for item_id, target_id, position in rejected:
            with self.subTest(target=target_id, position=position), self.assertRaises(services.MoveError):
                services.move_item(self.menu.pk, item_id, self.version(), target_id, position, self.user)
        services.move_item(self.menu.pk, b1.pk, self.version(), a1.pk, 'last-child', self.user)  # depth 3: ok

    def test_delete_item_returns_subtree_count(self):
        root = make_item(self.menu)
        make_item(self.menu, parent=make_item(self.menu, parent=root))
        self.assertEqual(services.delete_item(self.menu.pk, root.pk, self.version(), self.user), 3)
        self.assertFalse(MenuItem.objects.filter(patner_menu=self.menu).exists())

    def test_items_of_another_menu_are_not_found(self):
        other_item = make_item(make_menu(title='ACME-TEST Other'))
        with self.assertRaises(MenuItem.DoesNotExist):
            services.update_item(self.menu.pk, other_item.pk, self.version(), item_data(), self.user)
        with self.assertRaises(MenuItem.DoesNotExist):
            services.delete_item(self.menu.pk, other_item.pk, self.version(), self.user)

    def test_mutations_write_audit_lines_without_content(self):
        with self.assertLogs('primzel.audit', level='INFO') as logs:
            item = services.create_item(self.menu.pk, self.version(), item_data(name='ACME-TEST Secret label'),
                                        self.user)
        line = logs.output[0]
        for expected in ('action=item_created', 'menu_id={}'.format(self.menu.pk), 'item_id={}'.format(item.pk),
                         'user_id={}'.format(self.user.pk), 'schema={}'.format(connection.schema_name)):
            self.assertIn(expected, line)
        self.assertNotIn('Secret', line)
        self.assertNotIn('/acme-test/', line)


class TreeTests(ServiceTestCase):
    def test_serialize_tree_fields(self):
        hidden_category = make_category(is_public=False)
        item = make_item(self.menu, name='ACME-TEST Broken', link_type='category', link_category=hidden_category,
                         open_in_new_tab=True)
        node = services.serialize_tree(self.menu)['items'][0]
        self.assertEqual(node['id'], item.pk)
        self.assertEqual(node['target_id'], hidden_category.pk)
        self.assertEqual(node['target_label'], hidden_category.full_name)
        self.assertTrue(node['broken'])
        self.assertIsNone(node['url'])
        self.assertTrue(node['new_tab'])
        self.assertEqual(services.serialize_tree(self.menu)['version'], self.version())

    def test_build_nav_tree_drops_hidden_and_broken_items_with_their_children(self):
        shown = make_item(self.menu, name='ACME-TEST Shown')
        make_item(self.menu, name='ACME-TEST Child', parent=shown)
        hidden = make_item(self.menu, name='ACME-TEST Hidden', is_public=False)
        make_item(self.menu, name='ACME-TEST Under hidden', parent=hidden)
        make_item(self.menu, name='ACME-TEST Broken', link_type='category',
                  link_category=make_category(is_public=False))
        make_item(self.menu, name='ACME-TEST Last')

        tree = services.build_nav_tree(self.menu)

        self.assertEqual([n['label'] for n in tree], ['ACME-TEST Shown', 'ACME-TEST Last'])
        self.assertEqual([n['label'] for n in tree[0]['children']], ['ACME-TEST Child'])
        self.assertEqual(tree[0]['url'], '/acme-test/')


class MenuServiceTests(ServiceTestCase):
    def test_create_rename_make_primary_and_delete_menu(self):
        menu = services.create_menu({'title': 'ACME-TEST New'}, self.user)
        services.update_menu(menu.pk, {'title': 'ACME-TEST Renamed', 'make_primary': True}, self.user)
        menu.refresh_from_db()
        self.assertEqual((menu.title, menu.is_primary), ('ACME-TEST Renamed', True))
        make_item(menu)
        self.assertEqual(services.delete_menu(menu.pk, self.user), 1)
        self.assertFalse(Menu.objects.filter(pk=menu.pk).exists())

    def test_invalid_menu_title(self):
        with self.assertRaises(services.InvalidData) as ctx:
            services.create_menu({'title': ''}, self.user)
        self.assertIn('title', ctx.exception.errors)
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.configurable_menu.tests.test_services --noinput`
Expected: ERROR, `ImportError: cannot import name 'services'`.

- [ ] **Step 3: Replace the forms**

`apps/dashboard/configurable_menu/forms.py`:
```python
"""Validation for menu JSON payloads. ModelForm runs the model's clean() as well."""
from django import forms
from oscar.core.loading import get_model

PartnerConfigurableMenu = get_model('configurable_menu', 'PartnerConfigurableMenu')
PartnerConfigurableMenuItem = get_model('configurable_menu', 'PartnerConfigurableMenuItem')


class MenuForm(forms.ModelForm):
    class Meta:
        model = PartnerConfigurableMenu
        fields = ['title']


class MenuItemDataForm(forms.ModelForm):
    class Meta:
        model = PartnerConfigurableMenuItem
        fields = ['name', 'link_type', 'link_category', 'link_product', 'link_page', 'link_url', 'is_public',
                  'open_in_new_tab']
```

- [ ] **Step 4: Add the audit logger**

In `e_store_primzel/settings/logging.py`, add this entry inside the `'loggers': {` dict. It reuses the existing handlers, so retention is unchanged:
```python
        'primzel.audit': {
            'handlers': ['console', 'logstash'],
            'level': 'INFO',
            'propagate': False,
        },
```
`assertLogs` still captures it in tests, because it attaches its own handler.

- [ ] **Step 5: Implement the services**

`apps/dashboard/configurable_menu/services.py`:
```python
"""Reads and writes for navigation menus. Views stay thin; every rule lives here.

All item lookups are scoped to the menu given by the caller. Item mutations lock the menu row,
check the editor's version (409 on mismatch) and bump it.
"""
import logging

from django.db import connection, transaction
from django.db.models import Max
from django.utils.translation import gettext as _
from oscar.core.loading import get_model

from apps.dashboard.configurable_menu.forms import MenuForm, MenuItemDataForm

Menu = get_model('configurable_menu', 'PartnerConfigurableMenu')
MenuItem = get_model('configurable_menu', 'PartnerConfigurableMenuItem')

audit_logger = logging.getLogger('primzel.audit')

TREEBEARD_POSITIONS = {'before': 'left', 'after': 'right', 'first-child': 'first-child', 'last-child': 'last-child'}


class InvalidData(Exception):
    def __init__(self, errors):
        super().__init__('invalid data')
        self.errors = errors


class MoveError(Exception):
    pass


class StaleMenuError(Exception):
    pass


def audit(action, user, menu_id, item_id=None):
    # Ids only: no labels, URLs or other content in logs.
    audit_logger.info('menu_audit action=%s menu_id=%s item_id=%s user_id=%s schema=%s', action, menu_id,
                      item_id if item_id is not None else '-', getattr(user, 'pk', None), connection.schema_name)


def _form_errors(form):
    return {field: [str(message) for message in messages] for field, messages in form.errors.items()}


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
            'broken': url is None,
            'children': [],
        })
    return {'version': menu.version, 'items': roots}


def build_nav_tree(menu):
    """What customers see: visible items with a working link, minus subtrees of skipped items."""
    roots, stack, skip_below = [], [], None
    for item in _menu_items(menu):
        if skip_below is not None and item.depth > skip_below:
            continue
        skip_below = None
        url = item.get_link_url()
        if not item.is_public or url is None:
            skip_below = item.depth
            continue
        _attach(roots, stack, item.depth,
                {'label': item.name, 'url': url, 'new_tab': item.open_in_new_tab, 'children': []})
    return roots


def create_menu(data, user):
    form = MenuForm({'title': data.get('title', '')})
    if not form.is_valid():
        raise InvalidData(_form_errors(form))
    menu = form.save()
    audit('menu_created', user, menu.pk)
    return menu


def update_menu(menu_id, data, user):
    with transaction.atomic():
        menu = Menu.objects.select_for_update().get(pk=menu_id)
        if 'title' in data:
            form = MenuForm({'title': data.get('title') or ''}, instance=menu)
            if not form.is_valid():
                raise InvalidData(_form_errors(form))
            form.save()
            audit('menu_renamed', user, menu.pk)
        if data.get('make_primary') is True and not menu.is_primary:
            menu.make_primary()
            audit('menu_set_primary', user, menu.pk)
    return menu


def delete_menu(menu_id, user):
    with transaction.atomic():
        menu = Menu.objects.select_for_update().get(pk=menu_id)
        count = MenuItem.objects.filter(patner_menu=menu).count()
        menu.delete()
    audit('menu_deleted', user, menu_id)
    return count


def create_item(menu_id, version, data, user, parent_id=None):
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
    with transaction.atomic():
        menu = _lock_menu(menu_id, version)
        item = _get_item(menu, item_id)
        count = item.get_descendant_count() + 1
        item.delete()
        menu.touch()
    audit('item_deleted', user, menu_id, item_id)
    return count
```

- [ ] **Step 6: Run the tests to verify they pass**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.configurable_menu --noinput`
Expected: all `test_models` and `test_services` tests pass.

- [ ] **Step 7: Commit**

```bash
git add apps/dashboard/configurable_menu/forms.py apps/dashboard/configurable_menu/services.py apps/dashboard/configurable_menu/tests/test_services.py e_store_primzel/settings/logging.py
git commit -m "feat(menus): service layer with move validation, version check and audit log (#48)"
```

---

### Task 3: Storefront menu tag, nav partial and theme template

**Files:**
- Modify: `apps/dashboard/configurable_menu/templatetags/menu_tags.py` (whole file)
- Create: `templates/oscar/partials/configurable_menu_nav.html`
- Modify: `templates/localhost_db/templates/oscar/partials/nav_primary.html` (whole file)
- Create: `apps/dashboard/configurable_menu/tests/test_menu_tags.py`

**Interfaces:**
- Consumes (Task 2): `services.build_nav_tree(menu)`.
- Produces:
  - `menu_tags.primary_menu_cache_key(menu) -> str`.
  - The `{% menu_tree as menu_items %}` tag, which takes no arguments.
  - The partial `oscar/partials/configurable_menu_nav.html`. It expects `menu_items` (the nav tree) and renders `<li>` elements for a Bootstrap 4 `ul.navbar-nav`.

- [ ] **Step 1: Write the failing tests**

`apps/dashboard/configurable_menu/tests/test_menu_tags.py`:
```python
from unittest import mock

from django.core.cache import cache
from django.db import connection
from django.template import Context, Template
from django_tenants.test.cases import TenantTestCase

from apps.dashboard.configurable_menu import services
from apps.dashboard.configurable_menu.templatetags import menu_tags
from apps.dashboard.configurable_menu.tests.utils import make_item, make_menu, make_user


class MenuTreeTagTests(TenantTestCase):
    def setUp(self):
        cache.clear()
        self.user = make_user('acme-test-staff', staff=True)

    def test_no_primary_menu_gives_empty_list(self):
        make_item(make_menu())
        self.assertEqual(menu_tags.menu_tree(), [])

    def test_returns_nested_tree_of_the_primary_menu(self):
        make_item(make_menu(title='ACME-TEST Not primary'), name='ACME-TEST Elsewhere')
        menu = make_menu(primary=True)
        parent = make_item(menu, name='ACME-TEST Parent')
        make_item(menu, name='ACME-TEST Child', parent=parent)
        tree = menu_tags.menu_tree()
        self.assertEqual([n['label'] for n in tree], ['ACME-TEST Parent'])
        self.assertEqual([n['label'] for n in tree[0]['children']], ['ACME-TEST Child'])

    def test_cache_key_includes_the_tenant_schema(self):
        menu = make_menu(primary=True)
        self.assertEqual(menu_tags.primary_menu_cache_key(menu),
                         'menus:{}:primary:{}'.format(connection.schema_name, menu.version))

    def test_tree_is_cached_until_the_menu_changes(self):
        menu = make_menu(primary=True)
        make_item(menu, name='ACME-TEST First')
        with mock.patch.object(menu_tags, 'build_nav_tree', wraps=services.build_nav_tree) as build:
            menu_tags.menu_tree()
            menu_tags.menu_tree()
            self.assertEqual(build.call_count, 1)
            menu.refresh_from_db()
            services.create_item(menu.pk, menu.version, {'name': 'ACME-TEST Second', 'link_type': 'url',
                                                         'link_url': '/acme-test/2/', 'is_public': True}, self.user)
            labels = [n['label'] for n in menu_tags.menu_tree()]
            self.assertEqual(build.call_count, 2)
        self.assertEqual(labels, ['ACME-TEST First', 'ACME-TEST Second'])


class NavPartialTests(TenantTestCase):
    def render(self, menu_items):
        template = Template("{% include 'oscar/partials/configurable_menu_nav.html' %}")
        return template.render(Context({'menu_items': menu_items}))

    def test_escapes_labels_and_urls_and_marks_new_tab_links(self):
        html = self.render([{'label': '<b>ACME-TEST</b>', 'url': '/acme-test/?a=1&b="x"', 'new_tab': True,
                             'children': []}])
        self.assertIn('&lt;b&gt;ACME-TEST&lt;/b&gt;', html)
        self.assertIn('&amp;b=&quot;x&quot;', html)
        self.assertIn('target="_blank" rel="noopener"', html)

    def test_renders_three_levels(self):
        html = self.render([{'label': 'ACME-TEST L1', 'url': '/1/', 'new_tab': False, 'children': [
            {'label': 'ACME-TEST L2', 'url': '/2/', 'new_tab': False, 'children': [
                {'label': 'ACME-TEST L3', 'url': '/3/', 'new_tab': False, 'children': []}]}]}])
        for label in ('ACME-TEST L1', 'ACME-TEST L2', 'ACME-TEST L3'):
            self.assertIn(label, html)
        self.assertIn('dropdown-menu', html)
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.configurable_menu.tests.test_menu_tags --noinput`
Expected: FAIL/ERROR. `primary_menu_cache_key` is missing, and the partial template doesn't exist.

- [ ] **Step 3: Rewrite the template tag**

`apps/dashboard/configurable_menu/templatetags/menu_tags.py`:
```python
"""Storefront navigation: {% menu_tree as menu_items %} gives the primary menu as a nested list."""
from django import template
from django.core.cache import cache
from django.db import connection
from oscar.core.loading import get_model

from apps.dashboard.configurable_menu.services import build_nav_tree

register = template.Library()
Menu = get_model('configurable_menu', 'PartnerConfigurableMenu')

CACHE_TIMEOUT = 15 * 60


def primary_menu_cache_key(menu):
    # The schema keeps stores apart; the version changes on every menu edit.
    return 'menus:{}:primary:{}'.format(connection.schema_name, menu.version)


@register.simple_tag(name='menu_tree')
def menu_tree():
    menu = Menu.objects.filter(is_primary=True).first()
    if menu is None:
        return []
    key = primary_menu_cache_key(menu)
    tree = cache.get(key)
    if tree is None:
        tree = build_nav_tree(menu)
        cache.set(key, tree, CACHE_TIMEOUT)
    return tree
```

- [ ] **Step 4: Create the nav partial**

`templates/oscar/partials/configurable_menu_nav.html`:
```django
{% comment %}
Navigation menu items for a Bootstrap 4 ul.navbar-nav. Expects menu_items: a list of
{label, url, new_tab, children} (see services.build_nav_tree). Up to 3 levels.
{% endcomment %}
{% for item in menu_items %}
    {% if item.children %}
        <li class="nav-item dropdown">
            <a class="nav-link dropdown-toggle" href="{{ item.url }}" id="menu-nav-{{ forloop.counter }}" role="button"
               data-toggle="dropdown" aria-haspopup="true" aria-expanded="false">{{ item.label }}</a>
            <div class="dropdown-menu" aria-labelledby="menu-nav-{{ forloop.counter }}">
                <a class="dropdown-item font-weight-bold" href="{{ item.url }}"{% if item.new_tab %} target="_blank" rel="noopener"{% endif %}>{{ item.label }}</a>
                <div class="dropdown-divider"></div>
                {% for child in item.children %}
                    <a class="dropdown-item" href="{{ child.url }}"{% if child.new_tab %} target="_blank" rel="noopener"{% endif %}>{{ child.label }}</a>
                    {% for grandchild in child.children %}
                        <a class="dropdown-item pl-5 small" href="{{ grandchild.url }}"{% if grandchild.new_tab %} target="_blank" rel="noopener"{% endif %}>{{ grandchild.label }}</a>
                    {% endfor %}
                {% endfor %}
            </div>
        </li>
    {% else %}
        <li class="nav-item">
            <a class="nav-link" href="{{ item.url }}"{% if item.new_tab %} target="_blank" rel="noopener"{% endif %}>{{ item.label }}</a>
        </li>
    {% endif %}
{% endfor %}
```

- [ ] **Step 5: Rewrite the theme's nav template**

`templates/localhost_db/templates/oscar/partials/nav_primary.html`. Oscar 4's `nav_primary.html` has a `nav_items` block. The old override used a `nav_dropdown` block that no longer exists, so it had no effect.
```django
{% extends 'oscar/partials/nav_primary.html' %}
{% load menu_tags %}

{% block nav_items %}
    {% menu_tree as menu_items %}
    {% if menu_items %}
        {% include 'oscar/partials/configurable_menu_nav.html' %}
    {% else %}
        {# No primary menu (or nothing visible): keep Oscar's default "Browse store" dropdown. #}
        {{ block.super }}
    {% endif %}
{% endblock %}
```

- [ ] **Step 6: Run the tests to verify they pass**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.configurable_menu --noinput`
Expected: all tests pass.

- [ ] **Step 7: Commit**

```bash
git add apps/dashboard/configurable_menu/templatetags/menu_tags.py templates/oscar/partials/configurable_menu_nav.html templates/localhost_db/templates/oscar/partials/nav_primary.html apps/dashboard/configurable_menu/tests/test_menu_tags.py
git commit -m "fix(menus): render the primary menu as nested storefront dropdowns, cached per store (#48)"
```

---

### Task 4: Staff-only views, JSON API, URLs, preview and sidebar

**Files:**
- Modify: `apps/dashboard/configurable_menu/views.py` (whole file)
- Modify: `apps/dashboard/configurable_menu/apps.py` (whole file)
- Modify: `apps/dashboard/apps.py:15-44` (`get_urls`)
- Modify: `e_store_primzel/settings/base.py:107-121` (the "Configurable Partner Menu" sidebar entry)
- Create: `templates/oscar/dashboard/configurable_menu/menu_preview.html`
- Create (placeholders replaced in Tasks 5 and 6): `templates/oscar/dashboard/configurable_menu/menu_list.html`, `menu_editor.html`
- Create: `apps/dashboard/configurable_menu/tests/test_views.py`

**Interfaces:**
- Consumes (Task 2): all `services` functions and exceptions. (Task 3): the partial `oscar/partials/configurable_menu_nav.html`.
- Produces, in namespace `dashboard:configurable_menu`. URL names, with paths relative to `/dashboard/menus/`:
  - Pages: `menu-list` (``), `menu-editor` (`<menu_id>/`), `menu-preview` (`<menu_id>/preview/`).
  - Menu JSON: `menu-create` (`create/`), `menu-update` (`<menu_id>/update/`), `menu-delete` (`<menu_id>/delete/`), `menu-tree` (`<menu_id>/tree/`).
  - Item JSON: `item-create` (`<menu_id>/items/`), `item-update` (`<menu_id>/items/<item_id>/`), `item-move` (`<menu_id>/items/<item_id>/move/`), `item-delete` (`<menu_id>/items/<item_id>/delete/`).
  - Search: `link-targets` (`link-targets/?type=&q=` → `{"results": [{"id", "text"}]}`, select2's format).
- Template context:
  - `menu_list.html`: `menus` (each with `item_count`) and `strings` (dict).
  - `menu_editor.html`: `menu`, `link_types`, `target_types` and `strings`.

- [ ] **Step 1: Write the failing view tests**

`apps/dashboard/configurable_menu/tests/test_views.py`:
```python
import json

from django.urls import reverse
from django_tenants.test.cases import TenantTestCase
from django_tenants.test.client import TenantClient

from apps.dashboard.configurable_menu.tests.utils import (Menu, MenuItem, make_category, make_item, make_menu,
                                                          make_user)

NS = 'dashboard:configurable_menu:'


class ViewTestCase(TenantTestCase):
    def setUp(self):
        self.client = TenantClient(self.tenant)
        self.staff = make_user('acme-test-staff', staff=True)
        self.menu = make_menu()

    def post_json(self, name, payload, *args, client=None):
        return (client or self.client).post(reverse(NS + name, args=args), data=json.dumps(payload),
                                            content_type='application/json')

    def version(self):
        self.menu.refresh_from_db()
        return self.menu.version


class AccessTests(ViewTestCase):
    def urls(self):
        item = make_item(self.menu)
        m, i = self.menu.pk, item.pk
        gets = [reverse(NS + 'menu-list'), reverse(NS + 'menu-editor', args=(m,)),
                reverse(NS + 'menu-tree', args=(m,)), reverse(NS + 'menu-preview', args=(m,)),
                reverse(NS + 'link-targets') + '?type=category']
        posts = [reverse(NS + 'menu-create'), reverse(NS + 'menu-update', args=(m,)),
                 reverse(NS + 'menu-delete', args=(m,)), reverse(NS + 'item-create', args=(m,)),
                 reverse(NS + 'item-update', args=(m, i)), reverse(NS + 'item-move', args=(m, i)),
                 reverse(NS + 'item-delete', args=(m, i))]
        return gets, posts

    def test_non_staff_and_partner_dashboard_users_are_denied(self):
        gets, posts = self.urls()
        for user in (make_user('acme-test-customer'), make_user('acme-test-partner', partner_dashboard=True)):
            self.client.force_login(user)
            for url in gets:
                with self.subTest(user=user.username, url=url):
                    self.assertEqual(self.client.get(url).status_code, 403)
            for url in posts:
                with self.subTest(user=user.username, url=url):
                    self.assertEqual(self.client.post(url, '{}', content_type='application/json').status_code, 403)
        self.assertTrue(Menu.objects.filter(pk=self.menu.pk).exists())

    def test_anonymous_users_are_redirected_to_login(self):
        gets, _ = self.urls()
        self.client.logout()
        for url in gets:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 302)

    def test_staff_can_open_pages(self):
        self.client.force_login(self.staff)
        gets, _ = self.urls()
        for url in gets:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 200)

    def test_csrf_is_enforced(self):
        client = TenantClient(self.tenant, enforce_csrf_checks=True)
        client.force_login(self.staff)
        response = self.post_json('menu-create', {'title': 'ACME-TEST'}, client=client)
        self.assertEqual(response.status_code, 403)


class ApiTests(ViewTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.staff)

    def test_item_flow_create_update_move_delete(self):
        data = {'name': 'ACME-TEST A', 'link_type': 'url', 'link_url': '/a/', 'is_public': True,
                'open_in_new_tab': False}
        a = self.post_json('item-create', dict(data, version=self.version()), self.menu.pk).json()['item']['id']
        b = self.post_json('item-create', dict(data, name='ACME-TEST B', version=self.version()),
                           self.menu.pk).json()['item']['id']
        response = self.post_json('item-update', dict(data, name='ACME-TEST A2', version=self.version()),
                                  self.menu.pk, a)
        self.assertEqual(response.status_code, 200)
        response = self.post_json('item-move', {'version': self.version(), 'target_id': b,
                                                'position': 'first-child'}, self.menu.pk, a)
        self.assertEqual(response.status_code, 200)
        tree = self.client.get(reverse(NS + 'menu-tree', args=(self.menu.pk,))).json()
        self.assertEqual(tree['items'][0]['children'][0]['label'], 'ACME-TEST A2')
        response = self.post_json('item-delete', {'version': self.version()}, self.menu.pk, b)
        self.assertEqual(response.json(), {'deleted': 2})

    def test_errors_map_to_status_codes(self):
        item = make_item(self.menu)
        other_item = make_item(make_menu(title='ACME-TEST Other'))
        stale = self.post_json('item-update', {'version': 'stale', 'name': 'x'}, self.menu.pk, item.pk)
        self.assertEqual(stale.status_code, 409)
        invalid = self.post_json('item-update', {'version': self.version(), 'name': 'ACME-TEST', 'link_type': 'url',
                                                 'link_url': 'javascript:alert(1)', 'is_public': True},
                                 self.menu.pk, item.pk)
        self.assertEqual(invalid.status_code, 400)
        self.assertIn('link_url', invalid.json()['errors'])
        bad_move = self.post_json('item-move', {'version': self.version(), 'target_id': other_item.pk,
                                                'position': 'after'}, self.menu.pk, item.pk)
        self.assertEqual(bad_move.status_code, 400)
        other_menu = self.post_json('item-delete', {'version': self.version()}, self.menu.pk, other_item.pk)
        self.assertEqual(other_menu.status_code, 404)
        self.assertTrue(MenuItem.objects.filter(pk=other_item.pk).exists())
        not_json = self.client.post(reverse(NS + 'menu-create'), 'not json', content_type='application/json')
        self.assertEqual(not_json.status_code, 400)
        bad_id = self.post_json('item-move', {'version': self.version(), 'target_id': 'abc'}, self.menu.pk, item.pk)
        self.assertEqual(bad_id.status_code, 400)

    def test_menu_endpoints(self):
        created = self.post_json('menu-create', {'title': 'ACME-TEST New'}).json()
        self.assertEqual(created['url'], reverse(NS + 'menu-editor', args=(created['id'],)))
        self.post_json('menu-update', {'make_primary': True}, created['id'])
        self.assertTrue(Menu.objects.get(pk=created['id']).is_primary)
        self.assertEqual(self.post_json('menu-delete', {}, created['id']).status_code, 200)
        self.assertFalse(Menu.objects.filter(pk=created['id']).exists())

    def test_link_target_search_returns_public_objects_only_and_is_capped(self):
        make_category(name='ACME-TEST Hidden shirts', is_public=False)
        for number in range(25):
            make_category(name='ACME-TEST Shirts {:02d}'.format(number))
        url = reverse(NS + 'link-targets')
        results = self.client.get(url, {'type': 'category', 'q': 'shirts'}).json()['results']
        self.assertEqual(len(results), 20)
        self.assertNotIn('Hidden', ' '.join(r['text'] for r in results))
        self.assertEqual(self.client.get(url, {'type': 'nope'}).status_code, 400)

    def test_preview_renders_items_and_allows_same_origin_framing(self):
        make_item(self.menu, name='ACME-TEST Preview item')
        response = self.client.get(reverse(NS + 'menu-preview', args=(self.menu.pk,)))
        self.assertContains(response, 'ACME-TEST Preview item')
        self.assertEqual(response['X-Frame-Options'], 'SAMEORIGIN')

    def test_legacy_urls_redirect(self):
        response = self.client.get('/dashboard/partner-configurable-menu/')
        self.assertRedirects(response, reverse(NS + 'menu-list'), status_code=301)
        response = self.client.get('/dashboard/partner-configurable-menu/{}/menuitems'.format(self.menu.pk))
        self.assertRedirects(response, reverse(NS + 'menu-editor', args=(self.menu.pk,)), status_code=301)
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.configurable_menu.tests.test_views --noinput`
Expected: ERROR, `NoReverseMatch` for `menu-list`.

- [ ] **Step 3: Replace the views**

`apps/dashboard/configurable_menu/views.py`:
```python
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
```

- [ ] **Step 4: Replace the app config (URLs and permissions)**

`apps/dashboard/configurable_menu/apps.py`:
```python
from django.urls import path
from django.utils.translation import gettext_lazy as _
from oscar.core.application import OscarDashboardConfig


class ConfigurableMenuConfig(OscarDashboardConfig):
    name = 'apps.dashboard.configurable_menu'
    label = 'configurable_menu'
    verbose_name = _('Configurable Menu')
    namespace = 'configurable_menu'
    # Staff only. Menus are store-wide, so partner dashboard access must not grant them.
    default_permissions = ['is_staff']
    permissions_map = {}

    def get_urls(self):
        from apps.dashboard.configurable_menu import views
        urls = [
            path('', views.MenuListView.as_view(), name='menu-list'),
            path('create/', views.MenuCreateView.as_view(), name='menu-create'),
            path('link-targets/', views.LinkTargetsView.as_view(), name='link-targets'),
            path('<int:menu_id>/', views.MenuEditorView.as_view(), name='menu-editor'),
            path('<int:menu_id>/update/', views.MenuUpdateView.as_view(), name='menu-update'),
            path('<int:menu_id>/delete/', views.MenuDeleteView.as_view(), name='menu-delete'),
            path('<int:menu_id>/tree/', views.MenuTreeView.as_view(), name='menu-tree'),
            path('<int:menu_id>/preview/', views.MenuPreviewView.as_view(), name='menu-preview'),
            path('<int:menu_id>/items/', views.ItemCreateView.as_view(), name='item-create'),
            path('<int:menu_id>/items/<int:item_id>/', views.ItemUpdateView.as_view(), name='item-update'),
            path('<int:menu_id>/items/<int:item_id>/move/', views.ItemMoveView.as_view(), name='item-move'),
            path('<int:menu_id>/items/<int:item_id>/delete/', views.ItemDeleteView.as_view(), name='item-delete'),
        ]
        return self.post_process_urls(urls)
```

- [ ] **Step 5: Mount at `menus/` with legacy redirects**

In `apps/dashboard/apps.py`, at the top of `get_urls`, add the import:
```python
        from apps.dashboard.configurable_menu.views import legacy_redirect
```
Replace these two lines:
```python
            path('partner-configurable-menu/',
                 include((self.configurable_menu_app.urls[0], 'configurable_menu'), namespace='configurable_menu')),
```
with:
```python
            path('menus/',
                 include((self.configurable_menu_app.urls[0], 'configurable_menu'), namespace='configurable_menu')),
            path('partner-configurable-menu/', legacy_redirect),
            path('partner-configurable-menu/create/', legacy_redirect),
            path('partner-configurable-menu/<int:menu_id>/<path:rest>', legacy_redirect),
```

- [ ] **Step 6: Update the sidebar entry**

In `e_store_primzel/settings/base.py`, replace the whole `'Configurable Partner Menu'` dict (label, icon and both children) with:
```python
    {
        'label': _('Navigation menus'),
        'icon': 'fas fa-bars',
        'url_name': 'dashboard:configurable_menu:menu-list',
    },
```

- [ ] **Step 7: Create the preview template and placeholder pages**

`templates/oscar/dashboard/configurable_menu/menu_preview.html`. It renders inside an iframe with the store's own base template and styles. Dropdowns are shown expanded so every level is visible.
```django
{% extends 'oscar/base.html' %}
{% load i18n %}

{% block title %}{% trans "Menu preview" %}{% endblock %}

{% block extrastyles %}
    {{ block.super }}
    <style>
        .menu-preview-nav .dropdown-menu { display: block; position: static; float: none; }
        .menu-preview-nav .navbar-nav { flex-wrap: wrap; align-items: flex-start; }
    </style>
{% endblock %}

{% block layout %}
    <nav class="navbar navbar-expand navbar-dark bg-dark menu-preview-nav">
        <ul class="navbar-nav mr-auto">
            {% include 'oscar/partials/configurable_menu_nav.html' %}
        </ul>
    </nav>
    {% if not menu_items %}
        <p class="p-3 text-muted">{% trans "Nothing to show: this menu has no visible items." %}</p>
    {% endif %}
{% endblock %}
```

Create temporary placeholders, which Tasks 5 and 6 replace:

`templates/oscar/dashboard/configurable_menu/menu_list.html`:
```django
{% extends 'oscar/dashboard/layout.html' %}
{% block dashboard_content %}{% for menu in menus %}<p>{{ menu.title }}</p>{% endfor %}{% endblock %}
```
`templates/oscar/dashboard/configurable_menu/menu_editor.html`:
```django
{% extends 'oscar/dashboard/layout.html' %}
{% block dashboard_content %}<p>{{ menu.title }}</p>{% endblock %}
```

- [ ] **Step 8: Run the tests to verify they pass**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.configurable_menu --noinput`
Expected: all tests pass. If `test_staff_can_open_pages` fails on the dashboard layout (for example a missing context processor), read the traceback and fix the template or view. Don't weaken the access checks.

- [ ] **Step 9: Commit**

```bash
git add apps/dashboard/configurable_menu/views.py apps/dashboard/configurable_menu/apps.py apps/dashboard/apps.py e_store_primzel/settings/base.py templates/oscar/dashboard/configurable_menu/menu_preview.html templates/oscar/dashboard/configurable_menu/menu_list.html templates/oscar/dashboard/configurable_menu/menu_editor.html apps/dashboard/configurable_menu/tests/test_views.py
git commit -m "feat(menus): staff-only JSON API, preview and /dashboard/menus/ URLs (#48)"
```

---

### Task 5: Menus list page

**Files:**
- Modify: `templates/oscar/dashboard/configurable_menu/menu_list.html` (whole file)
- Create: `apps/dashboard/configurable_menu/static/configurable_menu/menu-list.js`

**Interfaces:**
- Consumes (Task 4): URL names `menu-create`, `menu-update` and `menu-delete`; context `menus` and `strings`.
- Produces: none.

- [ ] **Step 1: Write the list template**

`templates/oscar/dashboard/configurable_menu/menu_list.html`:
```django
{% extends 'oscar/dashboard/layout.html' %}
{% load i18n static %}

{% block title %}{% trans "Navigation menus" %} | {{ block.super }}{% endblock %}

{% block breadcrumbs %}
    <nav aria-label="breadcrumb">
        <ol class="breadcrumb">
            <li class="breadcrumb-item"><a href="{% url 'dashboard:index' %}">{% trans "Dashboard" %}</a></li>
            <li class="breadcrumb-item active" aria-current="page">{% trans "Navigation menus" %}</li>
        </ol>
    </nav>
{% endblock %}

{% block headertext %}{% trans "Navigation menus" %}{% endblock %}

{% block dashboard_content %}
<div id="menu-list" data-create-url="{% url 'dashboard:configurable_menu:menu-create' %}">
    {% csrf_token %}
    <div class="d-flex justify-content-between align-items-center mb-3">
        <p class="text-muted mb-0">{% trans "The primary menu is shown in the store's navigation bar." %}</p>
        <button type="button" class="btn btn-primary" data-toggle="modal" data-target="#new-menu-modal">{% trans "New menu" %}</button>
    </div>
    <div class="alert alert-danger d-none" data-role="message" role="alert"></div>

    {% if menus %}
        <table class="table table-striped table-bordered">
            <thead>
                <tr>
                    <th scope="col">{% trans "Title" %}</th>
                    <th scope="col">{% trans "Items" %}</th>
                    <th scope="col">{% trans "Last updated" %}</th>
                    <th scope="col"><span class="sr-only">{% trans "Actions" %}</span></th>
                </tr>
            </thead>
            <tbody>
            {% for menu in menus %}
                <tr data-update-url="{% url 'dashboard:configurable_menu:menu-update' menu.pk %}"
                    data-delete-url="{% url 'dashboard:configurable_menu:menu-delete' menu.pk %}"
                    data-title="{{ menu.title }}" data-primary="{{ menu.is_primary|yesno:'1,0' }}">
                    <td>
                        <span data-role="title">
                            <a href="{{ menu.get_absolute_url }}">{{ menu.title }}</a>
                            {% if menu.is_primary %}<span class="badge badge-success ml-1">{% trans "Primary" %}</span>{% endif %}
                        </span>
                        <form class="form-inline d-none" data-role="rename-form">
                            <label class="sr-only" for="rename-{{ menu.pk }}">{% trans "Menu title" %}</label>
                            <input id="rename-{{ menu.pk }}" class="form-control form-control-sm mr-2" name="title"
                                   value="{{ menu.title }}" maxlength="250" required>
                            <button class="btn btn-sm btn-primary mr-1" type="submit">{% trans "Save" %}</button>
                            <button class="btn btn-sm btn-secondary" type="button" data-action="cancel-rename">{% trans "Cancel" %}</button>
                        </form>
                    </td>
                    <td>{{ menu.item_count }}</td>
                    <td>{{ menu.updated_at|date:"SHORT_DATETIME_FORMAT" }}</td>
                    <td class="text-right text-nowrap">
                        <a class="btn btn-sm btn-primary" href="{{ menu.get_absolute_url }}">{% trans "Edit" %}</a>
                        {% if not menu.is_primary %}
                            <button type="button" class="btn btn-sm btn-outline-success" data-action="make-primary">{% trans "Set as primary" %}</button>
                        {% endif %}
                        <button type="button" class="btn btn-sm btn-outline-secondary" data-action="rename">{% trans "Rename" %}</button>
                        <button type="button" class="btn btn-sm btn-outline-danger" data-action="delete">{% trans "Delete" %}</button>
                    </td>
                </tr>
            {% endfor %}
            </tbody>
        </table>
    {% else %}
        <p class="text-muted">{% trans "No menus yet. Create one to build your store's navigation." %}</p>
    {% endif %}

    <div class="modal fade" id="new-menu-modal" tabindex="-1" role="dialog" aria-labelledby="new-menu-title" aria-hidden="true">
        <div class="modal-dialog" role="document">
            <form class="modal-content" data-role="create-form" novalidate>
                <div class="modal-header">
                    <h5 class="modal-title" id="new-menu-title">{% trans "New menu" %}</h5>
                    <button type="button" class="close" data-dismiss="modal" aria-label="{% trans 'Close' %}"><span aria-hidden="true">&times;</span></button>
                </div>
                <div class="modal-body">
                    <label for="new-menu-input">{% trans "Title" %}</label>
                    <input id="new-menu-input" class="form-control" name="title" maxlength="250" required>
                    <div class="invalid-feedback" data-error-for="title"></div>
                </div>
                <div class="modal-footer">
                    <button type="button" class="btn btn-secondary" data-dismiss="modal">{% trans "Cancel" %}</button>
                    <button type="submit" class="btn btn-primary">{% trans "Create and edit" %}</button>
                </div>
            </form>
        </div>
    </div>
</div>
{{ strings|json_script:"menu-list-strings" }}
{% endblock %}

{% block extrascripts %}
    {{ block.super }}
    <script src="{% static 'configurable_menu/menu-list.js' %}"></script>
{% endblock %}
```

- [ ] **Step 2: Write the list script**

`apps/dashboard/configurable_menu/static/configurable_menu/menu-list.js`:
```js
/* Navigation menus list: create (modal), rename (inline), set primary, delete. */
(function ($) {
  'use strict';

  $(function () {
    var $root = $('#menu-list');
    if (!$root.length) { return; }
    var strings = JSON.parse(document.getElementById('menu-list-strings').textContent);
    var csrf = $root.find('input[name=csrfmiddlewaretoken]').val();
    var $message = $root.find('[data-role=message]');

    function post(url, payload) {
      return $.ajax({
        url: url, method: 'POST', contentType: 'application/json', dataType: 'json',
        data: JSON.stringify(payload || {}), headers: {'X-CSRFToken': csrf}
      });
    }

    function firstError(xhr) {
      var errors = (xhr.responseJSON && xhr.responseJSON.errors) || {};
      var keys = Object.keys(errors);
      return keys.length ? errors[keys[0]][0] : strings.failed;
    }

    function showError(xhr) {
      $message.text(firstError(xhr)).removeClass('d-none');
    }

    function format(template, values) {
      return template.replace(/%\((\w+)\)s/g, function (_, key) { return values[key]; });
    }

    // Create
    var $createForm = $root.find('[data-role=create-form]');
    $('#new-menu-modal').on('shown.bs.modal', function () { $('#new-menu-input').trigger('focus'); });
    $createForm.on('submit', function (event) {
      event.preventDefault();
      var $input = $createForm.find('[name=title]');
      $input.removeClass('is-invalid');
      post($root.data('createUrl'), {title: $.trim($input.val())})
        .done(function (data) { window.location.href = data.url; })
        .fail(function (xhr) {
          $input.addClass('is-invalid');
          $createForm.find('[data-error-for=title]').text(firstError(xhr));
        });
    });

    // Row actions
    $root.on('click', '[data-action]', function () {
      var $row = $(this).closest('tr');
      var action = $(this).data('action');
      if (action === 'rename') {
        $row.find('[data-role=title]').addClass('d-none');
        $row.find('[data-role=rename-form]').removeClass('d-none').find('input').trigger('focus').trigger('select');
      } else if (action === 'cancel-rename') {
        $row.find('[data-role=rename-form]').addClass('d-none');
        $row.find('[data-role=title]').removeClass('d-none');
      } else if (action === 'make-primary') {
        post($row.data('updateUrl'), {make_primary: true})
          .done(function () { window.location.reload(); }).fail(showError);
      } else if (action === 'delete') {
        var template = String($row.data('primary')) === '1' ? strings.confirmDeletePrimary : strings.confirmDelete;
        if (window.confirm(format(template, {title: $row.data('title')}))) {
          post($row.data('deleteUrl')).done(function () { window.location.reload(); }).fail(showError);
        }
      }
    });

    $root.on('submit', '[data-role=rename-form]', function (event) {
      event.preventDefault();
      var $row = $(this).closest('tr');
      post($row.data('updateUrl'), {title: $.trim($(this).find('[name=title]').val())})
        .done(function () { window.location.reload(); }).fail(showError);
    });

    $root.on('keydown', '[data-role=rename-form] input', function (event) {
      if (event.key === 'Escape') { $(this).closest('tr').find('[data-action=cancel-rename]').trigger('click'); }
    });
  });
})(jQuery);
```

- [ ] **Step 3: Check the static file is found and the page renders**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py findstatic configurable_menu/menu-list.js`
Expected: one path under `apps/dashboard/configurable_menu/static/`.

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.configurable_menu --noinput`
Expected: all tests pass.

- [ ] **Step 4: Manual check in the browser**

Start the stack (`make dev.up`) and sign in to `http://localhost:8081/dashboard/` as a staff user. Open **Navigation menus**, then:
- Create a menu: you land in the editor.
- Go back to the list and rename the menu with Enter, then cancel a rename with Escape.
- Set a menu as primary: the badge moves to it.
- Delete a non-primary menu, then the primary one: the second confirmation warns that the store will have no menu.

- [ ] **Step 5: Commit**

```bash
git add templates/oscar/dashboard/configurable_menu/menu_list.html apps/dashboard/configurable_menu/static/configurable_menu/menu-list.js
git commit -m "feat(menus): menus list page with create, rename, set primary and delete (#48)"
```

---

### Task 6: Interactive menu editor page

**Files:**
- Modify: `templates/oscar/dashboard/configurable_menu/menu_editor.html` (whole file)
- Create: `apps/dashboard/configurable_menu/static/configurable_menu/menu-editor.js`
- Create: `apps/dashboard/configurable_menu/static/configurable_menu/menu-editor.css`

**Interfaces:**
- Consumes (Task 4): URL names `menu-tree`, `item-create`, `item-update`, `item-move`, `item-delete`, `link-targets` and `menu-preview`; context `menu`, `link_types`, `target_types` and `strings`. Tree JSON shape from Task 2's `serialize_tree`.
- Produces: none.

- [ ] **Step 1: Write the editor template**

`templates/oscar/dashboard/configurable_menu/menu_editor.html`:
```django
{% extends 'oscar/dashboard/layout.html' %}
{% load i18n static %}

{% block title %}{{ menu.title }} | {% trans "Navigation menus" %} | {{ block.super }}{% endblock %}

{% block extrastyles %}
    {{ block.super }}
    <link rel="stylesheet" href="{% static 'configurable_menu/menu-editor.css' %}">
{% endblock %}

{% block breadcrumbs %}
    <nav aria-label="breadcrumb">
        <ol class="breadcrumb">
            <li class="breadcrumb-item"><a href="{% url 'dashboard:index' %}">{% trans "Dashboard" %}</a></li>
            <li class="breadcrumb-item"><a href="{% url 'dashboard:configurable_menu:menu-list' %}">{% trans "Navigation menus" %}</a></li>
            <li class="breadcrumb-item active" aria-current="page">{{ menu.title }}</li>
        </ol>
    </nav>
{% endblock %}

{% block headertext %}
    {{ menu.title }}
    {% if menu.is_primary %}<span class="badge badge-success align-middle">{% trans "Primary" %}</span>{% endif %}
{% endblock %}

{% block dashboard_content %}
<div id="menu-editor" class="menu-editor"
     data-tree-url="{% url 'dashboard:configurable_menu:menu-tree' menu.pk %}"
     data-create-url="{% url 'dashboard:configurable_menu:item-create' menu.pk %}"
     data-update-url="{% url 'dashboard:configurable_menu:item-update' menu.pk 0 %}"
     data-move-url="{% url 'dashboard:configurable_menu:item-move' menu.pk 0 %}"
     data-delete-url="{% url 'dashboard:configurable_menu:item-delete' menu.pk 0 %}"
     data-targets-url="{% url 'dashboard:configurable_menu:link-targets' %}"
     data-preview-url="{% url 'dashboard:configurable_menu:menu-preview' menu.pk %}">
    {% csrf_token %}

    <div class="d-flex flex-wrap align-items-center mb-3">
        <div class="btn-group mr-auto" role="group" aria-label="{% trans 'Tree view' %}">
            <button type="button" class="btn btn-sm btn-outline-secondary" data-action="expand-all">{% trans "Expand all" %}</button>
            <button type="button" class="btn btn-sm btn-outline-secondary" data-action="collapse-all">{% trans "Collapse all" %}</button>
        </div>
        <button type="button" class="btn btn-primary" data-action="add-root">+ {% trans "Add item" %}</button>
    </div>

    <div class="alert menu-toast" data-role="toast" role="status" aria-live="polite"></div>

    <div class="row">
        <div class="col-lg-7 mb-3">
            <div class="card">
                <div class="card-body">
                    <div data-role="tree" role="tree" aria-label="{% trans 'Menu items' %}"></div>
                    <p class="small text-muted mt-3 mb-0">
                        {% trans "Drag ☰ to reorder or nest items (up to 3 levels). Keyboard: ↑/↓ to move focus, Enter to edit, Alt+↑/↓ to move, Alt+→/← to indent or outdent, Delete to remove." %}
                    </p>
                </div>
            </div>
        </div>
        <div class="col-lg-5 mb-3">
            <p class="text-muted" data-role="panel-empty">{% trans "Select an item to edit it, or add a new one." %}</p>
            <div class="card" data-role="panel" hidden>
                <div class="card-header font-weight-bold" data-role="panel-title"></div>
                <div class="card-body">
                    <form data-role="item-form" novalidate>
                        <div class="form-group">
                            <label for="menu-item-name">{% trans "Label" %}</label>
                            <input id="menu-item-name" name="name" class="form-control" maxlength="255" required>
                            <div class="invalid-feedback" data-error-for="name"></div>
                        </div>
                        <fieldset class="form-group">
                            <legend class="col-form-label pt-0">{% trans "Links to" %}</legend>
                            {% for value, label in link_types %}
                                <div class="custom-control custom-radio custom-control-inline">
                                    <input type="radio" id="menu-item-type-{{ value }}" name="link_type" value="{{ value }}" class="custom-control-input">
                                    <label class="custom-control-label" for="menu-item-type-{{ value }}">{{ label }}</label>
                                </div>
                            {% endfor %}
                            <div class="invalid-feedback d-block" data-error-for="link_type"></div>
                        </fieldset>
                        {% for value, label in target_types %}
                            <div class="form-group" data-link-field="{{ value }}">
                                <label for="menu-item-{{ value }}">{{ label }}</label>
                                <select id="menu-item-{{ value }}" name="link_{{ value }}" class="form-control" data-target-type="{{ value }}"></select>
                                <div class="invalid-feedback d-block" data-error-for="link_{{ value }}"></div>
                            </div>
                        {% endfor %}
                        <div class="form-group" data-link-field="url">
                            <label for="menu-item-url">{% trans "URL" %}</label>
                            <input id="menu-item-url" name="link_url" class="form-control" maxlength="500" placeholder="https://… or /path" aria-describedby="menu-item-url-help">
                            <small id="menu-item-url-help" class="form-text text-muted">{% trans "Starts with https://, http:// or /" %}</small>
                            <div class="invalid-feedback d-block" data-error-for="link_url"></div>
                        </div>
                        <div class="custom-control custom-switch">
                            <input type="checkbox" class="custom-control-input" id="menu-item-visible" name="is_public">
                            <label class="custom-control-label" for="menu-item-visible">{% trans "Visible" %}</label>
                        </div>
                        <div class="custom-control custom-switch mt-1">
                            <input type="checkbox" class="custom-control-input" id="menu-item-new-tab" name="open_in_new_tab">
                            <label class="custom-control-label" for="menu-item-new-tab">{% trans "Open in new tab" %}</label>
                        </div>
                        <div class="invalid-feedback d-block" data-error-for="__all__"></div>
                        <div class="d-flex mt-3">
                            <button type="button" class="btn btn-outline-danger" data-action="delete-selected">{% trans "Delete" %}</button>
                            <button type="button" class="btn btn-link" data-action="cancel">{% trans "Cancel" %}</button>
                            <button type="submit" class="btn btn-primary ml-auto">{% trans "Save" %}</button>
                        </div>
                    </form>
                </div>
            </div>
        </div>
    </div>

    <div class="card">
        <div class="card-header">{% trans "Preview" %} <small class="text-muted">{% trans "(hidden items and broken links are left out, as on the store)" %}</small></div>
        <iframe data-role="preview" class="menu-preview" title="{% trans 'Storefront menu preview' %}" sandbox="allow-same-origin"></iframe>
    </div>
</div>
{{ strings|json_script:"menu-editor-strings" }}
{% endblock %}

{% block extrascripts %}
    {{ block.super }}
    <script src="{% static 'configurable_menu/menu-editor.js' %}"></script>
{% endblock %}
```

- [ ] **Step 2: Write the editor styles**

`apps/dashboard/configurable_menu/static/configurable_menu/menu-editor.css`:
```css
.menu-editor ol.menu-tree { list-style: none; margin: 0; padding-left: 0; }
.menu-editor ol.menu-tree ol.menu-tree { padding-left: 1.75rem; min-height: .25rem; }
.menu-editor .menu-row {
  display: flex; align-items: center; gap: .5rem; padding: .35rem .5rem; margin: .15rem 0;
  border: 1px solid #dee2e6; border-radius: .25rem; background: #fff; cursor: pointer;
}
.menu-editor .menu-row:focus { outline: 2px solid #80bdff; outline-offset: 1px; }
.menu-editor .menu-row.active { border-color: #007bff; background: #e7f1ff; }
.menu-editor .menu-handle { cursor: move; color: #6c757d; padding: 0 .25rem; user-select: none; }
.menu-editor .menu-toggle { width: 1.5rem; padding: 0; text-decoration: none; }
.menu-editor .menu-toggle-spacer { display: inline-block; width: 1.5rem; }
.menu-editor .menu-label { font-weight: 600; }
.menu-editor .menu-actions { margin-left: auto; white-space: nowrap; }
.menu-editor .menu-placeholder { position: relative; height: 2rem; margin: .15rem 0; border: 2px dashed #007bff; border-radius: .25rem; }
.menu-editor .menu-toast { display: none; position: fixed; right: 1.5rem; bottom: 1.5rem; z-index: 2050; min-width: 14rem; }
.menu-editor .menu-preview { width: 100%; height: 18rem; border: 0; }
body.dragging, body.dragging * { cursor: move !important; }
li.menu-node.dragged { position: absolute; opacity: .6; z-index: 2000; }
```

- [ ] **Step 3: Write the editor script**

`apps/dashboard/configurable_menu/static/configurable_menu/menu-editor.js`:
```js
/* Menu editor: drag-and-drop/keyboard tree, edit panel, preview.
   Uses jQuery, jquery-sortable and select2, which the Oscar dashboard layout already loads.
   Every change is saved at once; after each save (or error) the tree is reloaded from the server,
   so the server stays the source of truth. User content is always inserted with .text(). */
(function ($) {
  'use strict';

  var MAX_DEPTH = 3;

  function format(template, values) {
    return template.replace(/%\((\w+)\)s/g, function (_, key) { return values[key]; });
  }

  function MenuEditor(element, strings) {
    var data = $(element).data();
    this.$root = $(element);
    this.strings = strings;
    this.urls = {
      tree: data.treeUrl, create: data.createUrl, update: data.updateUrl, move: data.moveUrl,
      remove: data.deleteUrl, targets: data.targetsUrl, preview: data.previewUrl
    };
    this.csrf = this.$root.find('input[name=csrfmiddlewaretoken]').val();
    this.$tree = this.$root.find('[data-role=tree]');
    this.$panel = this.$root.find('[data-role=panel]');
    this.$panelEmpty = this.$root.find('[data-role=panel-empty]');
    this.$form = this.$root.find('[data-role=item-form]');
    this.$preview = this.$root.find('[data-role=preview]');
    this.$toast = this.$root.find('[data-role=toast]');
    this.version = null;
    this.roots = [];
    this.items = {};
    this.collapsed = {};
    this.selectedId = null;
    this.newParentId = null;
    this.editing = false;
    this.focusId = null;
    this.renders = 0;
    this.bind();
    this.initPickers();
    this.loadTree();
  }

  MenuEditor.prototype.itemUrl = function (template, id) {
    return template.replace(/\/items\/0\//, '/items/' + id + '/');
  };

  /* ---------- server ---------- */

  MenuEditor.prototype.post = function (url, payload) {
    var self = this;
    return $.ajax({
      url: url, method: 'POST', contentType: 'application/json', dataType: 'json',
      data: JSON.stringify($.extend({version: this.version}, payload || {})),
      headers: {'X-CSRFToken': this.csrf}
    }).fail(function (xhr) { self.handleError(xhr); });
  };

  MenuEditor.prototype.handleError = function (xhr) {
    var body = xhr.responseJSON || {};
    var errors = body.errors || {};
    if (xhr.status === 409) {
      this.toast(this.strings.stale, 'warning');
    } else if (xhr.status === 400) {
      var shown = this.showFieldErrors(errors);
      this.toast(shown ? this.strings.fixErrors : ((errors.__all__ || [])[0] || this.strings.failed), 'danger');
    } else if (xhr.status === 403) {
      this.toast(this.strings.forbidden, 'danger');
    } else {
      this.toast(this.strings.failed, 'danger');
    }
    this.loadTree();
  };

  MenuEditor.prototype.loadTree = function () {
    var self = this;
    return $.getJSON(this.urls.tree).done(function (data) {
      self.version = data.version;
      self.roots = data.items;
      self.items = {};
      self.index(data.items, null, 1);
      if (self.selectedId && !self.items[self.selectedId]) { self.closePanel(); }
      self.renderTree();
      self.refreshPreview();
    });
  };

  MenuEditor.prototype.index = function (nodes, parentId, depth) {
    var self = this;
    nodes.forEach(function (node) {
      node.parentId = parentId;
      node.depth = depth;
      self.items[node.id] = node;
      self.index(node.children, node.id, depth + 1);
    });
  };

  MenuEditor.prototype.siblingsOf = function (node) {
    return node.parentId ? this.items[node.parentId].children : this.roots;
  };

  MenuEditor.prototype.subtreeHeight = function (id) {
    var self = this;
    return this.items[id].children.reduce(function (height, child) {
      return Math.max(height, 1 + self.subtreeHeight(child.id));
    }, 0);
  };

  MenuEditor.prototype.countDescendants = function (node) {
    var self = this;
    return node.children.reduce(function (sum, child) { return sum + 1 + self.countDescendants(child); }, 0);
  };

  /* ---------- tree ---------- */

  MenuEditor.prototype.renderTree = function () {
    var $old = this.$tree.children('ol.menu-tree');
    if ($old.length && $old.data('sortable')) { $old.sortable('destroy'); }
    this.$tree.empty();
    if (!this.roots.length) {
      this.$tree.append($('<p class="text-muted mb-2">').text(this.strings.empty));
    }
    this.$tree.append(this.buildList(this.roots));
    this.initSortable();
    if (this.focusId && this.items[this.focusId]) {
      this.$tree.find('li[data-id=' + this.focusId + '] > .menu-row').trigger('focus');
    }
  };

  MenuEditor.prototype.buildList = function (nodes) {
    var self = this;
    var $list = $('<ol class="menu-tree" role="group">');
    nodes.forEach(function (node, index) { $list.append(self.buildItem(node, index, nodes.length)); });
    return $list;
  };

  MenuEditor.prototype.button = function (action, text, extraClass) {
    return $('<button type="button">').addClass(extraClass || 'dropdown-item').attr('data-action', action).text(text);
  };

  MenuEditor.prototype.buildItem = function (node, index, count) {
    var s = this.strings;
    var a = s.actions;
    var $li = $('<li class="menu-node">').attr('data-id', node.id);
    var $row = $('<div class="menu-row" tabindex="0" role="treeitem">')
      .attr('aria-level', node.depth)
      .toggleClass('active', node.id === this.selectedId);

    if (node.children.length) {
      var collapsed = !!this.collapsed[node.id];
      $row.attr('aria-expanded', String(!collapsed));
      $row.append(this.button('toggle', collapsed ? '▸' : '▾', 'btn btn-link btn-sm menu-toggle')
        .attr('aria-label', collapsed ? a.expand : a.collapse));
    } else {
      $row.append('<span class="menu-toggle-spacer"></span>');
    }
    $row.append($('<span class="menu-handle" aria-hidden="true">').text('☰'));
    $row.append($('<span class="menu-label">').text(node.label));
    $row.append($('<span class="badge badge-light">')
      .text(s.types[node.link_type] + (node.target_label ? ': ' + node.target_label : '')));
    if (!node.visible) { $row.append($('<span class="badge badge-secondary">').text(s.hidden)); }
    if (node.broken) { $row.append($('<span class="badge badge-warning">').text(s.broken)); }

    var canNest = node.depth < MAX_DEPTH;
    var canIndent = index > 0 && node.depth + this.subtreeHeight(node.id) < MAX_DEPTH;
    var $menu = $('<div class="dropdown-menu dropdown-menu-right">')
      .append(this.button('add-child', a.addChild).prop('disabled', !canNest))
      .append(this.button('move-up', a.moveUp).prop('disabled', index === 0))
      .append(this.button('move-down', a.moveDown).prop('disabled', index === count - 1))
      .append(this.button('indent', a.indent).prop('disabled', !canIndent))
      .append(this.button('outdent', a.outdent).prop('disabled', !node.parentId))
      .append('<div class="dropdown-divider"></div>')
      .append(this.button('delete', a.delete).addClass('text-danger'));
    var $actions = $('<span class="menu-actions">');
    if (canNest) {
      $actions.append(this.button('add-child', '+', 'btn btn-sm btn-outline-primary mr-1').attr('aria-label', a.addChild));
    }
    $actions.append($('<span class="dropdown d-inline-block">')
      .append($('<button type="button" class="btn btn-sm btn-light" data-toggle="dropdown" aria-haspopup="true" aria-expanded="false">')
        .attr('aria-label', a.more).text('⋯'))
      .append($menu));
    $row.append($actions);

    $li.append($row);
    var $children = this.buildList(node.children);
    if (this.collapsed[node.id]) { $children.addClass('d-none'); }
    $li.append($children);
    return $li;
  };

  MenuEditor.prototype.initSortable = function () {
    var self = this;
    this.renders += 1;
    this.$tree.children('ol.menu-tree').sortable({
      group: 'menu-tree-' + this.renders,
      handle: '.menu-handle',
      itemSelector: 'li.menu-node',
      containerSelector: 'ol.menu-tree',
      placeholder: '<li class="menu-placeholder"></li>',
      isValidTarget: function ($item, container) {
        if ($.contains($item[0], container.el[0])) { return false; }
        var depth = container.el.parents('li.menu-node').not($item).length + 1;
        return depth + self.subtreeHeight(+$item.data('id')) <= MAX_DEPTH;
      },
      onDrop: function ($item, container, _super, event) {
        _super($item, container, _super, event);
        self.dropped($item);
      }
    });
  };

  MenuEditor.prototype.dropped = function ($item) {
    var id = +$item.data('id');
    var $prev = $item.prev('li.menu-node');
    var $next = $item.next('li.menu-node');
    var $parent = $item.parent().closest('li.menu-node');
    var payload;
    if ($prev.length) {
      payload = {target_id: +$prev.data('id'), position: 'after'};
    } else if ($next.length) {
      payload = {target_id: +$next.data('id'), position: 'before'};
    } else if ($parent.length) {
      payload = {target_id: +$parent.data('id'), position: 'first-child'};
    } else {
      payload = {target_id: null};
    }
    this.move(id, payload);
  };

  MenuEditor.prototype.move = function (id, payload) {
    var self = this;
    this.focusId = id;
    this.post(this.itemUrl(this.urls.move, id), payload).done(function () {
      self.toast(self.strings.moved, 'success');
      self.loadTree();
    });
  };

  MenuEditor.prototype.action = function (name, id) {
    var node = this.items[id];
    var siblings = node ? this.siblingsOf(node) : [];
    var index = node ? siblings.indexOf(node) : -1;
    switch (name) {
      case 'toggle':
        this.collapsed[id] = !this.collapsed[id];
        this.focusId = id;
        this.renderTree();
        break;
      case 'add-child':
        if (node.depth < MAX_DEPTH) { this.collapsed[id] = false; this.openNew(id); }
        break;
      case 'move-up':
        if (index > 0) { this.move(id, {target_id: siblings[index - 1].id, position: 'before'}); }
        break;
      case 'move-down':
        if (index < siblings.length - 1) { this.move(id, {target_id: siblings[index + 1].id, position: 'after'}); }
        break;
      case 'indent':
        if (index > 0 && node.depth + this.subtreeHeight(id) < MAX_DEPTH) {
          this.collapsed[siblings[index - 1].id] = false;
          this.move(id, {target_id: siblings[index - 1].id, position: 'last-child'});
        }
        break;
      case 'outdent':
        if (node.parentId) { this.move(id, {target_id: node.parentId, position: 'after'}); }
        break;
      case 'delete':
        this.deleteItem(id);
        break;
    }
  };

  MenuEditor.prototype.deleteItem = function (id) {
    var self = this;
    var node = this.items[id];
    var descendants = this.countDescendants(node);
    var question = descendants
      ? format(this.strings.confirmDeleteTree, {label: node.label, count: descendants})
      : format(this.strings.confirmDelete, {label: node.label});
    if (!window.confirm(question)) { return; }
    this.post(this.itemUrl(this.urls.remove, id)).done(function () {
      if (self.selectedId === id) { self.closePanel(); }
      self.toast(self.strings.deleted, 'success');
      self.loadTree();
    });
  };

  /* ---------- panel ---------- */

  MenuEditor.prototype.initPickers = function () {
    var self = this;
    this.$form.find('select[data-target-type]').each(function () {
      var $select = $(this);
      $select.select2({
        width: '100%',
        ajax: {
          url: self.urls.targets,
          delay: 250,
          data: function (params) { return {type: $select.data('targetType'), q: params.term || ''}; },
          processResults: function (data) { return data; }
        }
      });
    });
  };

  MenuEditor.prototype.setLinkType = function (type) {
    this.$form.find('[name=link_type]').prop('checked', false)
      .filter('[value="' + type + '"]').prop('checked', true);
    this.$form.find('[data-link-field]').each(function () {
      $(this).prop('hidden', $(this).data('linkField') !== type);
    });
  };

  MenuEditor.prototype.setPicker = function (type, id, label) {
    var $select = this.$form.find('select[data-target-type=' + type + ']');
    $select.empty();
    if (id) { $select.append(new Option(label, id, true, true)); }
    $select.trigger('change');
  };

  MenuEditor.prototype.fillForm = function (node) {
    var self = this;
    this.clearFieldErrors();
    this.$form.find('[name=name]').val(node ? node.label : '');
    ['category', 'product', 'page'].forEach(function (type) {
      var current = node && node.link_type === type;
      self.setPicker(type, current ? node.target_id : null, current ? node.target_label : '');
    });
    this.$form.find('[name=link_url]').val(node ? node.link_url : '');
    this.$form.find('[name=is_public]').prop('checked', node ? node.visible : true);
    this.$form.find('[name=open_in_new_tab]').prop('checked', node ? node.new_tab : false);
    this.setLinkType(node ? node.link_type : 'category');
  };

  MenuEditor.prototype.showPanel = function (title) {
    this.$panel.find('[data-role=panel-title]').text(title);
    this.$panelEmpty.prop('hidden', true);
    this.$panel.prop('hidden', false);
    this.editing = true;
  };

  MenuEditor.prototype.closePanel = function () {
    this.selectedId = null;
    this.newParentId = null;
    this.editing = false;
    this.$panel.prop('hidden', true);
    this.$panelEmpty.prop('hidden', false);
    this.$tree.find('.menu-row.active').removeClass('active');
  };

  MenuEditor.prototype.select = function (id) {
    this.selectedId = id;
    this.newParentId = null;
    this.focusId = id;
    this.$tree.find('.menu-row.active').removeClass('active');
    this.$tree.find('li[data-id=' + id + '] > .menu-row').addClass('active');
    this.fillForm(this.items[id]);
    this.showPanel(this.strings.editItem);
    this.$form.find('[data-action=delete-selected]').prop('hidden', false);
  };

  MenuEditor.prototype.openNew = function (parentId) {
    this.selectedId = null;
    this.newParentId = parentId;
    this.$tree.find('.menu-row.active').removeClass('active');
    this.fillForm(null);
    this.showPanel(this.strings.newItem);
    this.$form.find('[data-action=delete-selected]').prop('hidden', true);
    this.$form.find('[name=name]').trigger('focus');
  };

  MenuEditor.prototype.formData = function () {
    var type = this.$form.find('[name=link_type]:checked').val() || '';
    var picked = function (form, name) { return type === name ? (form.find('[name=link_' + name + ']').val() || null) : null; };
    return {
      name: $.trim(this.$form.find('[name=name]').val()),
      link_type: type,
      link_category: picked(this.$form, 'category'),
      link_product: picked(this.$form, 'product'),
      link_page: picked(this.$form, 'page'),
      link_url: type === 'url' ? $.trim(this.$form.find('[name=link_url]').val()) : '',
      is_public: this.$form.find('[name=is_public]').is(':checked'),
      open_in_new_tab: this.$form.find('[name=open_in_new_tab]').is(':checked')
    };
  };

  MenuEditor.prototype.save = function () {
    var self = this;
    var data = this.formData();
    this.clearFieldErrors();
    if (this.selectedId) {
      var id = this.selectedId;
      this.post(this.itemUrl(this.urls.update, id), data).done(function () {
        self.toast(self.strings.saved, 'success');
        self.loadTree();
      });
    } else {
      this.post(this.urls.create, $.extend(data, {parent_id: this.newParentId})).done(function (response) {
        self.toast(self.strings.created, 'success');
        self.loadTree().done(function () { self.select(response.item.id); });
      });
    }
  };

  MenuEditor.prototype.clearFieldErrors = function () {
    this.$form.find('.is-invalid').removeClass('is-invalid');
    this.$form.find('[data-error-for]').text('');
  };

  MenuEditor.prototype.showFieldErrors = function (errors) {
    var self = this;
    var shown = false;
    if (!this.editing) { return false; }
    Object.keys(errors).forEach(function (field) {
      var $target = self.$form.find('[data-error-for="' + field + '"]');
      if ($target.length) {
        $target.text(errors[field].join(' '));
        self.$form.find('[name="' + field + '"]').addClass('is-invalid');
        shown = true;
      }
    });
    return shown;
  };

  /* ---------- feedback ---------- */

  MenuEditor.prototype.toast = function (message, kind) {
    var $toast = this.$toast;
    clearTimeout(this.toastTimer);
    $toast.attr('class', 'alert menu-toast alert-' + kind).text(message).show();
    this.toastTimer = setTimeout(function () { $toast.fadeOut(200); }, kind === 'success' ? 2000 : 5000);
  };

  MenuEditor.prototype.refreshPreview = function () {
    this.$preview.attr('src', this.urls.preview + '?v=' + encodeURIComponent(this.version));
  };

  /* ---------- events ---------- */

  MenuEditor.prototype.bind = function () {
    var self = this;

    this.$root.on('click', '[data-action=add-root]', function () { self.openNew(null); });
    this.$root.on('click', '[data-action=expand-all]', function () { self.collapsed = {}; self.renderTree(); });
    this.$root.on('click', '[data-action=collapse-all]', function () {
      Object.keys(self.items).forEach(function (id) { if (self.items[id].children.length) { self.collapsed[id] = true; } });
      self.renderTree();
    });

    this.$tree.on('click', '[data-action]', function (event) {
      event.stopPropagation();
      if ($(this).prop('disabled')) { return; }
      self.action($(this).data('action'), +$(this).closest('li.menu-node').data('id'));
    });
    this.$tree.on('click', '.menu-row', function (event) {
      if ($(event.target).closest('.menu-actions, .menu-handle').length) { return; }
      self.select(+$(this).closest('li.menu-node').data('id'));
    });

    this.$tree.on('keydown', '.menu-row', function (event) {
      if (event.target !== this) { return; }
      var id = +$(this).closest('li.menu-node').data('id');
      var key = event.key;
      if (event.altKey && key === 'ArrowUp') { self.action('move-up', id); }
      else if (event.altKey && key === 'ArrowDown') { self.action('move-down', id); }
      else if (event.altKey && key === 'ArrowRight') { self.action('indent', id); }
      else if (event.altKey && key === 'ArrowLeft') { self.action('outdent', id); }
      else if (key === 'ArrowUp' || key === 'ArrowDown') {
        var $rows = self.$tree.find('.menu-row:visible');
        var next = $rows.index(this) + (key === 'ArrowUp' ? -1 : 1);
        if (next >= 0 && next < $rows.length) { $rows.eq(next).trigger('focus'); }
      }
      else if (key === 'Enter' || key === ' ') { self.select(id); }
      else if (key === 'Delete') { self.action('delete', id); }
      else { return; }
      event.preventDefault();
    });

    this.$form.on('change', '[name=link_type]', function () { self.setLinkType($(this).val()); });
    this.$form.on('submit', function (event) { event.preventDefault(); self.save(); });
    this.$form.on('click', '[data-action=cancel]', function () { self.closePanel(); });
    this.$form.on('click', '[data-action=delete-selected]', function () {
      if (self.selectedId) { self.deleteItem(self.selectedId); }
    });
  };

  $(function () {
    var element = document.getElementById('menu-editor');
    if (element) {
      new MenuEditor(element, JSON.parse(document.getElementById('menu-editor-strings').textContent));
    }
  });
})(jQuery);
```

- [ ] **Step 4: Check the static files are found and the tests still pass**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py findstatic configurable_menu/menu-editor.js configurable_menu/menu-editor.css`
Expected: two paths under `apps/dashboard/configurable_menu/static/`.

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.configurable_menu --noinput`
Expected: all tests pass.

- [ ] **Step 5: Manual check in the browser (dev stack, staff user)**

Open a menu in the editor with the browser console open, then check each of these. Each must work with **no console errors**.
1. **Add, edit and nest:**
   - Add three top-level items, one of each link type: category, product and URL. The pickers search as you type, and items appear without a page reload.
   - Add a child, then a grandchild. The **+** button disappears at level 3.
2. **Drag and drop:**
   - Drag to reorder items and to nest them.
   - Try to drag a parent with children to level 3: no drop zone appears.
3. **Keyboard:**
   - Tab into the tree; ↑/↓ moves focus and Enter opens the item.
   - Alt+↑/↓ moves the item, Alt+→/← indents and outdents, and Delete asks for confirmation.
4. **Validation:** save a URL item with `javascript:alert(1)`. The field shows an error and the tree is unchanged.
5. **Visibility and broken links:**
   - Turn Visible off: the item shows a **Hidden** badge and disappears from the preview.
   - Point an item at a category, then make that category non-public in Catalogue: the item shows **Broken link**.
6. **Concurrent edits:** open the same menu in two tabs and move an item in tab A. Then save in tab B: tab B shows the "changed by someone else" message and reloads the tree.
7. **Storefront:** set the menu as primary and open the storefront. The nav bar shows the menu with dropdowns, and the mobile (collapsed) nav still works.

- [ ] **Step 6: Commit**

```bash
git add templates/oscar/dashboard/configurable_menu/menu_editor.html apps/dashboard/configurable_menu/static/configurable_menu/
git commit -m "feat(menus): interactive drag-and-drop menu editor with live preview (#48)"
```

---

### Task 7: Remove the legacy pages and verify everything

**Files:**
- Delete: `apps/dashboard/configurable_menu/tables.py`
- Delete these files in `templates/oscar/dashboard/configurable_menu/`: `menu_row_actions.html`, `menuitem_form.html`, `menuitem_row_actions.html`, `menuitems_listing.html`, `partner_configurable_menu_form.html`, `partner_configurable_menu_listing.html`, `partnerconfigurablemenuitem_confirm_delete.html`
- Modify: `README.md` (one line in "Useful make commands" or a short "Navigation menus" note)

**Interfaces:**
- Consumes: everything above. Produces: none.

- [ ] **Step 1: Confirm nothing references the legacy files**

Run: `git grep -nE "configurable_menu\.tables|MenuItemTable|MenuTable|menuitems_listing|menuitem_form|partner_configurable_menu_(form|listing)|menu_row_actions|menuitem_row_actions|partnerconfigurablemenuitem_confirm_delete|partner-configurable-menu-" -- . ':!docs/'`
Expected: no output. If anything is listed, update that reference to the new URL names first.

- [ ] **Step 2: Delete the legacy files**

```bash
git rm apps/dashboard/configurable_menu/tables.py templates/oscar/dashboard/configurable_menu/menu_row_actions.html templates/oscar/dashboard/configurable_menu/menuitem_form.html templates/oscar/dashboard/configurable_menu/menuitem_row_actions.html templates/oscar/dashboard/configurable_menu/menuitems_listing.html templates/oscar/dashboard/configurable_menu/partner_configurable_menu_form.html templates/oscar/dashboard/configurable_menu/partner_configurable_menu_listing.html templates/oscar/dashboard/configurable_menu/partnerconfigurablemenuitem_confirm_delete.html
```

- [ ] **Step 3: Document it in the README**

In `README.md`, add after the "Useful make commands" code block:
```markdown
### Navigation menus

Staff manage the store's navigation at **Dashboard > Navigation menus** (`/dashboard/menus/`):
drag-and-drop tree (up to 3 levels), items linking to a category, product, flat page or URL, and a
live preview. The menu marked **Primary** is shown in the storefront nav bar.
```

- [ ] **Step 4: Run the full verification**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.configurable_menu utils.prestashop celery_tasks --noinput`
Expected: all tests pass.

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py makemigrations --check --dry-run`
Expected: `No changes detected`.

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py check`
Expected: `System check identified no issues`. Treebeard/Oscar warnings that already exist are acceptable; note them in the PR.

Run against the dev database: `make dev.migrate`. The migrations apply, and existing menus open in the editor.

- [ ] **Step 5: Commit**

```bash
git add -A apps/dashboard/configurable_menu templates/oscar/dashboard/configurable_menu README.md
git commit -m "chore(menus): remove legacy menu pages and document the editor (#48)"
```

---

## Spec coverage (self-review)

| Spec section (#48) | Task |
|---|---|
| §1 Menus list: row details, set primary, inline rename, delete warning, new-menu modal | 5 |
| §1 Editor: tree, drag, depth 3, badges, expand/collapse, row menu, keyboard, add / add child | 6 (UI), 2 (depth rule) |
| §1 Edit panel: label, link type, pickers, URL rules, visible, new tab, save/delete with count | 6, 1 (validation) |
| §1 Saving and feedback: immediate save, toasts, revert on error, 409 reload, empty state | 6, 2, 4 |
| §1 Preview: real storefront template, hidden items omitted | 4 (view/template), 6 (iframe) |
| §1 Sidebar entry and old-URL redirects | 4 |
| §2 Single primary (code + DB constraint), version, `get_absolute_url` | 1 |
| §2 New item fields, `clean()`, clearing other targets, `get_link_url()`, path ordering | 1 |
| §2 Migrations: add fields, data conversion, constraint; legacy fields kept | 1 |
| §3 Endpoints, menu scoping, version check, move rules, error format | 2, 4 |
| §4 Nested `menu_tree`, partial, nav_primary, fallback, schema-keyed cache | 3 |
| §5 Staff only in URL config and views, URL validation, escaping, CSRF, audit log | 1, 2, 4, 6 |
| §6 Code layout | all |
| §7 Automated tests and manual QA | 1–4 (tests), 5–6 (manual), 7 (full run) |

**Differences from the spec text (deliberate, no behaviour change):**
- **Search response format:** the link-target endpoint returns `{"results": [{"id", "text"}]}`, select2's native format, instead of `{id, label}`.
- **Link-type control:** it's rendered as inline radio buttons rather than a button group, which is simpler and accessible.
- **Cache freshness:** the storefront cache lasts 15 minutes. Menu edits show immediately (new version, new key). Changes to a linked product or category (e.g. made non-public) show within 15 minutes.
- **Legacy URLs:** they get permanent redirects, as the spec required. Old item-level URLs land on the menu's editor.

## Changes made during implementation

- **eggs theme (found in Task 3):** the live `eggs` theme renders the primary menu as a 3-column
  "Departments" mega-menu with an image per top-level item, and called `menu_tree depth=1`. With
  approval, it now uses the new nested tree (`menu_rows` filter for the grid), keeps item images, and
  its column headings are links.
- **Item images (approved with the above):** `POST <menu>/items/<item>/image/` (multipart `image`, or
  `remove=1`; needs `version`) via `services.set_item_image`. Uploads are checked with Pillow
  (`forms.ImageField`) and capped at 5 MB; audit actions `item_image_updated` / `item_image_removed`.
  The editor's tree data has `image_url`; the edit panel shows an Image field for saved items.
- **Tests:** a project `TenantTestCase` in `tests/utils.py` fills the tenant's required fields; view
  tests use plain file/static storage.
- **Editor form** has `class="no-widget-init"` so Oscar's `dashboard.js` does not re-initialise the
  AJAX pickers with default select2 options.
- **Preview page** loads Oscar's `oscar/css/styles.css`, since `oscar/base.html` loads no CSS.
- **Local setup:** with `LOCAL_STORAGE=s3`, new static files need `make dev.collectstatic.all`.

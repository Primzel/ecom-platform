# Configurable eggs storefront footer: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Store staff configure the eggs theme footer (links, promise boxes, social links, contact details, payment methods, copyright) from the dashboard, with no demo content and no tracking in the theme.

**Architecture:** Footer links come from a navigation menu flagged `is_footer` (configurable_menu app). Everything else is one `FooterSettings` row per store (settings app) edited on its own dashboard page and exposed to templates as a cached plain dict by the `store` context processor. The eggs theme renders one footer partial, `oscar/partials/footer.html`, in which every block shows only when it has content.

**Tech Stack:** Django 5.2, django-oscar, django-tenants (one schema per store), jQuery on the Oscar dashboard, Cartzilla (eggs) theme templates.

**Spec:** `docs/superpowers/specs/2026-12-23-eggs-configurable-footer-design.md`

## Global Constraints

- Branch `eggs-configurable-footer`, cut from `master` (already exists; the GTM and newsletter removals are committed on it).
- Every test value is obviously fake: `ACME-TEST…`, `example.test`. No real names, handles, phone numbers or URLs.
- Run tests in the dev container (the checkout is mounted at `/src/backend`): `docker exec -w /src/backend com.oscar.store python3 manage.py test <label> --noinput`.
- Staff only, deny by default: views use `StaffRequiredMixin` / `JsonApiView`; writes also call `_require_staff` in the service.
- Audit lines carry field names and ids only, never values.
- Cache keys include `connection.schema_name`.
- Templates autoescape; no `|safe` in any footer template. User content in dashboard JS goes in only with `.text()`, `.val()` or `.prop()`.
- Themes contain no tracking, tag-manager, analytics or marketing code. The footer adds no third-party hosts.
- Social links: `https` only, `target="_blank" rel="noopener noreferrer"`.
- Allowed promise-box icons: `rocket, delivery, truck, currency-exchange, support, card, security-check, gift, store, discount`. Social networks, in this order: `facebook, instagram, x, youtube, pinterest, linkedin` (no TikTok).
- Limits: 4 boxes; box title ≤ 60, text ≤ 120; social URL ≤ 500; copyright ≤ 200.
- Migrations are additive only.
- Commit messages end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## File map

| File | Change | Responsibility |
|---|---|---|
| `apps/dashboard/configurable_menu/models.py` | modify | `is_footer`, constraints, `make_footer()` |
| `apps/dashboard/configurable_menu/migrations/0012_menu_footer.py` | create (makemigrations) | field + 2 constraints |
| `apps/dashboard/configurable_menu/services.py` | modify | `make_footer` in `update_menu`; `build_footer_tree()` |
| `apps/dashboard/configurable_menu/views.py` | modify | `is_footer` in responses; list ordering and strings; editor flags |
| `apps/dashboard/configurable_menu/templatetags/menu_tags.py` | modify | `{% footer_menu_tree %}` |
| `templates/oscar/dashboard/configurable_menu/menu_list.html` | modify | Footer badge and buttons |
| `templates/oscar/dashboard/configurable_menu/menu_editor.html` | modify | Footer badge, rule hint, depth warning |
| `apps/dashboard/configurable_menu/static/configurable_menu/menu-list.js` | modify | `make-footer` / `unset-footer` actions |
| `apps/dashboard/settings/footer.py` | create | Icon and network registries; validators |
| `apps/dashboard/settings/models.py` | modify | `FooterSettings` |
| `apps/dashboard/settings/migrations/0010_footer_settings.py` | create (makemigrations) | table + singleton constraint |
| `apps/dashboard/settings/footer_services.py` | create | serialize, save (staff, version, audit, cache), storefront dict |
| `apps/dashboard/settings/views.py`, `apps.py` | modify | Footer page + data endpoint |
| `apps/dashboard/settings/templates/settings/dashboard/footer_settings.html` | create | Footer page |
| `apps/dashboard/settings/static/settings/footer-settings.js` | create | Footer page script |
| `e_store_primzel/settings/base.py` | modify | Dashboard nav entry |
| `apps/dashboard/settings/context_processors.py` | modify | `footer` in context |
| `templates/eggs/templates/oscar/partials/footer.html` | create | The eggs footer |
| `templates/eggs/templates/oscar/egg-base.html` | modify | Inline footer → include |
| `templates/eggs/templates/oscar/layout.html` | modify | Drop the second footer include |
| `apps/sandbox/scenarios.py`, `apps/sandbox/seeders/menus.py`, `apps/sandbox/seeders/footer.py`, `apps/sandbox/seeders/__init__.py` | modify/create | Sandbox data |

---

### Task 1: Footer menu flag on the menu model

**Files:**
- Modify: `apps/dashboard/configurable_menu/models.py` (class `PartnerConfigurableMenu`)
- Create: `apps/dashboard/configurable_menu/migrations/0012_menu_footer.py` (generated)
- Test: `apps/dashboard/configurable_menu/tests/test_models.py`

**Interfaces:**
- Produces: `PartnerConfigurableMenu.is_footer: bool`; `PartnerConfigurableMenu.make_footer() -> None` (atomic; unsets any other footer menu). DB constraints `configurable_menu_single_footer`, `configurable_menu_not_primary_and_footer`.

- [ ] **Step 1: Write the failing tests** (append to `test_models.py`; `IntegrityError`, `transaction`, `Menu`, `make_menu`, `TenantTestCase` are already imported there)

```python
class FooterMenuModelTests(TenantTestCase):
    def test_make_footer_moves_the_flag(self):
        first = make_menu(title='ACME-TEST Footer A')
        second = make_menu(title='ACME-TEST Footer B')
        first.make_footer()
        second.make_footer()
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual((first.is_footer, second.is_footer), (False, True))

    def test_database_allows_one_footer_menu(self):
        make_menu(title='ACME-TEST Footer A').make_footer()
        with self.assertRaises(IntegrityError), transaction.atomic():
            Menu.objects.create(title='ACME-TEST Footer B', is_footer=True)

    def test_database_refuses_a_menu_that_is_primary_and_footer(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            Menu.objects.create(title='ACME-TEST Both', is_primary=True, is_footer=True)

    def test_str_marks_the_footer_menu(self):
        menu = make_menu(title='ACME-TEST Footer')
        menu.make_footer()
        self.assertEqual(str(menu), 'ACME-TEST Footer (footer)')
```

- [ ] **Step 2: Run them and see them fail**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.configurable_menu.tests.test_models.FooterMenuModelTests --noinput`
Expected: errors such as `AttributeError: 'PartnerConfigurableMenu' object has no attribute 'make_footer'`.

- [ ] **Step 3: Implement.** In `models.py`, replace the body of `PartnerConfigurableMenu` from the fields through `make_primary` with:

```python
class PartnerConfigurableMenu(models.Model):
    title = models.CharField(max_length=250)
    is_primary = models.BooleanField(default=False)
    # The storefront footer's links. At most one menu, and never the primary menu.
    is_footer = models.BooleanField(_('Footer menu'), default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['is_primary'], condition=Q(is_primary=True),
                                    name='configurable_menu_single_primary'),
            models.UniqueConstraint(fields=['is_footer'], condition=Q(is_footer=True),
                                    name='configurable_menu_single_footer'),
            models.CheckConstraint(condition=~(Q(is_primary=True) & Q(is_footer=True)),
                                   name='configurable_menu_not_primary_and_footer'),
        ]

    def __str__(self):
        status = ' (primary)' if self.is_primary else ' (footer)' if self.is_footer else ''
        return '{title}{status}'.format(title=self.title, status=status)
```

Keep `get_absolute_url`, `version`, `touch` and `make_primary` unchanged, and add after `make_primary`:

```python
    def make_footer(self):
        with transaction.atomic():
            # Unset the others first: the database allows only one footer menu.
            type(self).objects.filter(is_footer=True).exclude(pk=self.pk).update(is_footer=False)
            self.is_footer = True
            self.save(update_fields=['is_footer', 'updated_at'])
```

- [ ] **Step 4: Generate the migration**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py makemigrations configurable_menu --name menu_footer`
Expected: `0012_menu_footer.py` with one `AddField` (`is_footer`) and two `AddConstraint` operations, depending on `0011_single_primary_menu`. Nothing else. If it contains other operations, stop and check the model diff.

- [ ] **Step 5: Run the tests and see them pass**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.configurable_menu.tests.test_models --noinput`
Expected: `OK`.

- [ ] **Step 6: Commit**

```bash
git add apps/dashboard/configurable_menu/models.py apps/dashboard/configurable_menu/migrations/0012_menu_footer.py apps/dashboard/configurable_menu/tests/test_models.py
git commit -m "feat(menus): flag one navigation menu as the footer menu"
```

---

### Task 2: Choose the footer menu from the menu list

**Files:**
- Modify: `apps/dashboard/configurable_menu/services.py` (`update_menu`)
- Modify: `apps/dashboard/configurable_menu/views.py` (`MenuListView`, `MenuUpdateView`)
- Modify: `templates/oscar/dashboard/configurable_menu/menu_list.html`
- Modify: `apps/dashboard/configurable_menu/static/configurable_menu/menu-list.js`
- Test: `apps/dashboard/configurable_menu/tests/test_services.py`, `tests/test_views.py`

**Interfaces:**
- Consumes: `Menu.make_footer()` (Task 1).
- Produces: `services.update_menu(menu_id, data, user)` accepts `data['make_footer']: bool` (true sets, false clears). Raises `ActionError` for primary↔footer conflicts and `InvalidData({'make_footer': [...]})` for a non-boolean. Audit actions `menu_set_footer`, `menu_unset_footer`. `MenuUpdateView` JSON gains `is_footer`.

- [ ] **Step 1: Write the failing service tests** (append to `test_services.py`)

```python
class FooterMenuServiceTests(ServiceTestCase):
    def test_set_and_clear_the_footer_menu(self):
        menu = make_menu(title='ACME-TEST Footer')
        services.update_menu(menu.pk, {'make_footer': True}, self.user)
        menu.refresh_from_db()
        self.assertTrue(menu.is_footer)
        services.update_menu(menu.pk, {'make_footer': False}, self.user)
        menu.refresh_from_db()
        self.assertFalse(menu.is_footer)

    def test_primary_and_footer_stay_separate(self):
        primary = make_menu(title='ACME-TEST Primary')
        primary.make_primary()
        with self.assertRaises(services.ActionError):
            services.update_menu(primary.pk, {'make_footer': True}, self.user)
        footer = make_menu(title='ACME-TEST Footer')
        footer.make_footer()
        with self.assertRaises(services.ActionError):
            services.update_menu(footer.pk, {'title': 'ACME-TEST Renamed', 'make_primary': True}, self.user)
        footer.refresh_from_db()
        # The whole request is refused: the rename is rolled back too.
        self.assertEqual((footer.title, footer.is_primary, footer.is_footer), ('ACME-TEST Footer', False, True))

    def test_make_footer_must_be_true_or_false(self):
        with self.assertRaises(services.InvalidData) as ctx:
            services.update_menu(self.menu.pk, {'make_footer': 'yes'}, self.user)
        self.assertIn('make_footer', ctx.exception.errors)

    def test_footer_changes_are_audited_with_ids_only(self):
        menu = make_menu(title='ACME-TEST Footer')
        with self.assertLogs('primzel.audit', 'INFO') as logs:
            services.update_menu(menu.pk, {'make_footer': True}, self.user)
        self.assertIn('action=menu_set_footer menu_id={}'.format(menu.pk), logs.output[0])
        self.assertNotIn('ACME-TEST Footer', logs.output[0])
```

- [ ] **Step 2: Write the failing view test** (add to class `ApiTests` in `test_views.py`)

```python
    def test_footer_menu_from_the_list(self):
        response = self.post_json('menu-update', {'make_footer': True}, self.menu.pk)
        self.assertEqual(response.json()['is_footer'], True)
        page = self.client.get(reverse(NS + 'menu-list'))
        self.assertContains(page, 'data-footer="1"')
        self.assertContains(page, 'data-action="unset-footer"')
        self.assertNotContains(page, 'data-action="make-primary"')
        self.assertEqual(self.post_json('menu-update', {'make_primary': True}, self.menu.pk).status_code, 400)
```

- [ ] **Step 3: Run and see them fail**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.configurable_menu.tests.test_services.FooterMenuServiceTests apps.dashboard.configurable_menu.tests.test_views.ApiTests.test_footer_menu_from_the_list --noinput`
Expected: failures (`make_footer` is ignored; no `is_footer` key).

- [ ] **Step 4: Implement the service.** In `update_menu`, replace the `make_primary` block with:

```python
        if data.get('make_primary') is True and not menu.is_primary:
            if menu.is_footer:
                raise ActionError(_('This menu is the footer menu. Remove it from the footer first.'))
            menu.make_primary()
            audit('menu_set_primary', user, menu.pk)
        if 'make_footer' in data:
            make_footer = data['make_footer']
            if not isinstance(make_footer, bool):
                raise InvalidData({'make_footer': [_('Send true or false.')]})
            if make_footer and not menu.is_footer:
                if menu.is_primary:
                    raise ActionError(_('The primary menu cannot also be the footer menu.'))
                menu.make_footer()
                audit('menu_set_footer', user, menu.pk)
            elif not make_footer and menu.is_footer:
                menu.is_footer = False
                menu.save(update_fields=['is_footer', 'updated_at'])
                audit('menu_unset_footer', user, menu.pk)
```

Both raises happen inside the existing `transaction.atomic()`, so a rename in the same request is rolled back.

- [ ] **Step 5: Implement the views.** In `views.py`:

`MenuListView.get_context_data`: change the ordering to `.order_by('-is_primary', '-is_footer', 'title')` and add to `ctx['strings']`:

```python
            'confirmDeleteFooter': _('"%(title)s" is the footer menu. Deleting it removes the links from the '
                                     "store's footer. Delete it and all its items?"),
```

`MenuUpdateView.handle` returns:

```python
        return {'id': menu.pk, 'title': menu.title, 'is_primary': menu.is_primary, 'is_footer': menu.is_footer}
```

- [ ] **Step 6: Update the list template.** In `menu_list.html`:

The intro paragraph becomes:

```django
        <p class="text-muted mb-0">{% trans "The primary menu is shown in the store's navigation bar. The footer menu gives the links in the store's footer." %}</p>
```

The `<tr ...>` attributes gain `data-footer="{{ menu.is_footer|yesno:'1,0' }}"` after `data-primary`.

After the Primary badge add:

```django
                            {% if menu.is_footer %}<span class="badge badge-info ml-1">{% trans "Footer" %}</span>{% endif %}
```

Replace the `{% if not menu.is_primary %} … {% endif %}` button block with:

```django
                        {% if not menu.is_primary and not menu.is_footer %}
                            <button type="button" class="btn btn-sm btn-outline-success" data-action="make-primary">{% trans "Set as primary" %}</button>
                            <button type="button" class="btn btn-sm btn-outline-info" data-action="make-footer">{% trans "Use in footer" %}</button>
                        {% elif menu.is_footer %}
                            <button type="button" class="btn btn-sm btn-outline-info" data-action="unset-footer">{% trans "Remove from footer" %}</button>
                        {% endif %}
```

- [ ] **Step 7: Update `menu-list.js`.** Change the header comment to `/* Navigation menus list: create (modal), rename (inline), set primary, footer menu, delete. */`. After the `make-primary` branch add:

```js
      } else if (action === 'make-footer' || action === 'unset-footer') {
        post($row.data('updateUrl'), {make_footer: action === 'make-footer'})
          .done(function () { window.location.reload(); }).fail(showError);
```

and replace the delete template line with:

```js
        var template = String($row.data('primary')) === '1' ? strings.confirmDeletePrimary
          : String($row.data('footer')) === '1' ? strings.confirmDeleteFooter : strings.confirmDelete;
```

- [ ] **Step 8: Run the menu tests**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.configurable_menu --noinput`
Expected: `OK`.

- [ ] **Step 9: Commit**

```bash
git add apps/dashboard/configurable_menu templates/oscar/dashboard/configurable_menu/menu_list.html
git commit -m "feat(menus): set or clear the footer menu from the menu list"
```

---

### Task 3: Footer menu tree for the storefront, and the editor hint

**Files:**
- Modify: `apps/dashboard/configurable_menu/services.py` (add `build_footer_tree` after `build_nav_tree`)
- Modify: `apps/dashboard/configurable_menu/templatetags/menu_tags.py`
- Modify: `apps/dashboard/configurable_menu/views.py` (`MenuEditorView.get_context_data`)
- Modify: `templates/oscar/dashboard/configurable_menu/menu_editor.html`
- Test: `apps/dashboard/configurable_menu/tests/test_menu_tags.py`, `tests/test_views.py`

**Interfaces:**
- Consumes: `build_nav_tree(menu)` nodes `{label, url, new_tab, image, children}`; `Menu.is_footer`.
- Produces: `services.build_footer_tree(menu) -> {'columns': [node with children (grandchildren cleared)], 'links': [leaf nodes]}`; `menu_tags.footer_menu_cache_key(menu) -> 'menus:<schema>:footer:<version>'`; template tag `{% footer_menu_tree as footer_menu %}` returning that dict (`{'columns': [], 'links': []}` when there is no footer menu).

- [ ] **Step 1: Write the failing tag tests** (append to `test_menu_tags.py`; `mock`, `cache`, `connection`, `services`, `menu_tags`, `make_item`, `make_menu`, `make_user` are already imported)

```python
EMPTY_FOOTER = {'columns': [], 'links': []}


class FooterMenuTreeTagTests(TenantTestCase):
    def setUp(self):
        cache.clear()
        self.user = make_user('acme-test-staff', staff=True)

    def footer_menu(self):
        menu = make_menu(title='ACME-TEST Footer')
        menu.make_footer()
        return menu

    def test_no_footer_menu_gives_nothing(self):
        make_item(make_menu(title='ACME-TEST Primary', primary=True))
        self.assertEqual(menu_tags.footer_menu_tree(), EMPTY_FOOTER)

    def test_items_with_children_are_columns_and_leaves_are_links(self):
        menu = self.footer_menu()
        shop = make_item(menu, name='ACME-TEST Shop')
        eggs = make_item(menu, name='ACME-TEST Eggs', parent=shop)
        make_item(menu, name='ACME-TEST Too deep', parent=eggs)
        make_item(menu, name='ACME-TEST Privacy', link_url='/acme-test/privacy/')
        tree = menu_tags.footer_menu_tree()
        self.assertEqual([c['label'] for c in tree['columns']], ['ACME-TEST Shop'])
        self.assertEqual([l['label'] for l in tree['columns'][0]['children']], ['ACME-TEST Eggs'])
        self.assertEqual(tree['columns'][0]['children'][0]['children'], [])
        self.assertEqual([(l['label'], l['url']) for l in tree['links']],
                         [('ACME-TEST Privacy', '/acme-test/privacy/')])

    def test_cache_key_includes_schema_and_version(self):
        menu = self.footer_menu()
        self.assertEqual(menu_tags.footer_menu_cache_key(menu),
                         'menus:{}:footer:{}'.format(connection.schema_name, menu.version))

    def test_tree_is_cached_until_the_menu_changes(self):
        menu = self.footer_menu()
        make_item(menu, name='ACME-TEST First')
        menu.touch()
        with mock.patch.object(menu_tags, 'build_footer_tree', wraps=services.build_footer_tree) as build:
            menu_tags.footer_menu_tree()
            menu_tags.footer_menu_tree()
            self.assertEqual(build.call_count, 1)
            menu.refresh_from_db()
            services.create_item(menu.pk, menu.version, {'name': 'ACME-TEST Second', 'link_type': 'url',
                                                         'link_url': '/acme-test/2/', 'is_public': True}, self.user)
            links = [l['label'] for l in menu_tags.footer_menu_tree()['links']]
            self.assertEqual(build.call_count, 2)
        self.assertEqual(links, ['ACME-TEST First', 'ACME-TEST Second'])
```

- [ ] **Step 2: Write the failing editor test** (add to class `ApiTests` in `test_views.py`)

```python
    def test_editor_explains_the_footer_rule_and_warns_when_too_deep(self):
        self.menu.make_footer()
        top = make_item(self.menu, name='ACME-TEST Top')
        child = make_item(self.menu, name='ACME-TEST Child', parent=top)
        page = self.client.get(reverse(NS + 'menu-editor', args=(self.menu.pk,)))
        self.assertContains(page, 'data-role="footer-hint"')
        self.assertNotContains(page, 'data-role="footer-too-deep"')
        make_item(self.menu, name='ACME-TEST Grandchild', parent=child)
        page = self.client.get(reverse(NS + 'menu-editor', args=(self.menu.pk,)))
        self.assertContains(page, 'data-role="footer-too-deep"')
```

- [ ] **Step 3: Run and see them fail**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.configurable_menu.tests.test_menu_tags.FooterMenuTreeTagTests apps.dashboard.configurable_menu.tests.test_views.ApiTests.test_editor_explains_the_footer_rule_and_warns_when_too_deep --noinput`
Expected: `AttributeError: ... has no attribute 'footer_menu_tree'` and a missing `footer-hint`.

- [ ] **Step 4: Add `build_footer_tree`** to `services.py`, right after `build_nav_tree`:

```python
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
```

- [ ] **Step 5: Add the tag** to `menu_tags.py`. Change the import to `from apps.dashboard.configurable_menu.services import build_footer_tree, build_nav_tree`, update the module docstring to mention `{% footer_menu_tree as footer_menu %}`, and add after `menu_tree`:

```python
def footer_menu_cache_key(menu):
    # The schema keeps stores apart; the version changes on every menu edit.
    return 'menus:{}:footer:{}'.format(connection.schema_name, menu.version)


@register.simple_tag(name='footer_menu_tree')
def footer_menu_tree():
    """The footer menu as {'columns': [...], 'links': [...]}; both empty when the store has no footer menu."""
    menu = Menu.objects.filter(is_footer=True).first()
    if menu is None:
        return {'columns': [], 'links': []}
    key = footer_menu_cache_key(menu)
    tree = cache.get(key)
    if tree is None:
        tree = build_footer_tree(menu)
        cache.set(key, tree, CACHE_TIMEOUT)
    return tree
```

- [ ] **Step 6: Editor context.** In `MenuEditorView.get_context_data`, before `return ctx`:

```python
        menu = self.object
        ctx['footer_too_deep'] = menu.is_footer and MenuItem.objects.filter(patner_menu=menu, depth__gt=2).exists()
```

- [ ] **Step 7: Editor template.** In `menu_editor.html`, after the Primary badge in `headertext`:

```django
    {% if menu.is_footer %}<span class="badge badge-info align-middle">{% trans "Footer" %}</span>{% endif %}
```

and directly after `{% csrf_token %}` inside `#menu-editor`:

```django
    {% if menu.is_footer %}
        <div class="alert alert-info" data-role="footer-hint">
            {% trans "This is the footer menu. Items with sub-items become footer columns; items without sub-items appear in the bottom row (for example Privacy or Terms)." %}
        </div>
        {% if footer_too_deep %}
            <div class="alert alert-warning" data-role="footer-too-deep">
                {% trans "The footer shows two levels. Items below the second level are not shown in the footer." %}
            </div>
        {% endif %}
    {% endif %}
```

- [ ] **Step 8: Run the menu tests**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.configurable_menu --noinput`
Expected: `OK`.

- [ ] **Step 9: Commit**

```bash
git add apps/dashboard/configurable_menu templates/oscar/dashboard/configurable_menu/menu_editor.html
git commit -m "feat(menus): footer menu tree tag (columns and bottom links) and editor hint"
```

---

### Task 4: Footer content rules and the `FooterSettings` model

**Files:**
- Create: `apps/dashboard/settings/footer.py`
- Modify: `apps/dashboard/settings/models.py` (append `FooterSettings`)
- Create: `apps/dashboard/settings/migrations/0010_footer_settings.py` (generated)
- Test: `apps/dashboard/settings/tests/test_footer.py`

**Interfaces:**
- Produces: `footer.FEATURE_ICONS: list[str]`, `footer.SOCIAL_NETWORKS: list[(key, label, icon)]`, `footer.SOCIAL_KEYS`, `footer.MAX_FEATURES`, `TITLE_MAX`, `TEXT_MAX`, `URL_MAX`, `COPYRIGHT_MAX`; `footer.clean_features(value) -> list[dict]`, `footer.clean_social_links(value) -> dict`, `footer.clean_copyright(value) -> str` (each raises `django.core.exceptions.ValidationError` with one message). `FooterSettings` fields `show_account_links, features, social_links, show_contact, show_payment_methods, copyright_text, updated_at`; `FooterSettings.SINGLETON_PK = 1`; `.version -> str`; `FooterSettings.current() -> FooterSettings | None`.

- [ ] **Step 1: Write the failing tests** (`apps/dashboard/settings/tests/test_footer.py`)

```python
"""Footer content rules and the FooterSettings row. All data is obviously fake (ACME-TEST, example.test)."""
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import SimpleTestCase

from apps.dashboard.settings import footer
from apps.dashboard.settings.models import FooterSettings
from apps.dashboard.settings.tests.utils import TenantTestCase


def box(**fields):
    return dict({'icon': 'delivery', 'title': 'ACME-TEST Delivery', 'text': 'ACME-TEST text'}, **fields)


class FeatureRulesTests(SimpleTestCase):
    def test_valid_boxes_are_stripped(self):
        self.assertEqual(footer.clean_features([box(title='  ACME-TEST Delivery  ', text='')]), [box(text='')])
        self.assertEqual(footer.clean_features([]), [])

    def test_invalid_boxes_are_refused(self):
        cases = {
            'not a list': {'icon': 'delivery'},
            'too many': [box()] * 5,
            'icon outside the list': [box(icon='rocket fa-spin')],
            'unknown key': [dict(box(), color='red')],
            'missing key': [{'icon': 'delivery', 'title': 'ACME-TEST'}],
            'empty title': [box(title='   ')],
            'long title': [box(title='A' * 61)],
            'long text': [box(text='A' * 121)],
            'title not text': [box(title=5)],
            'two lines': [box(title='ACME-TEST\nsecond line')],
        }
        for name, value in cases.items():
            with self.subTest(name):
                with self.assertRaises(ValidationError):
                    footer.clean_features(value)


class SocialRulesTests(SimpleTestCase):
    def test_keeps_set_links_and_drops_empty_ones(self):
        self.assertEqual(
            footer.clean_social_links({'x': 'https://example.test/acme-test', 'facebook': '', 'youtube': None}),
            {'x': 'https://example.test/acme-test'})

    def test_only_https_links_with_a_host(self):
        for url in ['http://example.test/', 'javascript:alert(1)', 'https://', '//example.test/',
                    'https://user:secret@example.test/', ' https://example.test/', 'https://example.test/\x00',
                    'https://exa mple.test/', 'https://[::1', 'https://example.test/' + 'a' * 500, 5]:
            with self.subTest(url=url):
                with self.assertRaises(ValidationError):
                    footer.clean_social_links({'facebook': url})

    def test_unknown_networks_and_non_objects_are_refused(self):
        for value in [{'tiktok': 'https://example.test/'}, ['https://example.test/']]:
            with self.subTest(value=value):
                with self.assertRaises(ValidationError):
                    footer.clean_social_links(value)


class CopyrightRulesTests(SimpleTestCase):
    def test_copyright_is_one_stripped_line(self):
        self.assertEqual(footer.clean_copyright('  ACME-TEST ©  '), 'ACME-TEST ©')
        for value in ['A' * 201, 'ACME-TEST\nline', None]:
            with self.subTest(value=value):
                with self.assertRaises(ValidationError):
                    footer.clean_copyright(value)


class FooterSettingsModelTests(TenantTestCase):
    def test_defaults_and_a_single_row(self):
        self.assertIsNone(FooterSettings.current())
        row = FooterSettings.objects.create(pk=FooterSettings.SINGLETON_PK)
        self.assertEqual(
            (row.show_account_links, row.features, row.social_links, row.show_contact, row.show_payment_methods,
             row.copyright_text),
            (True, [], {}, False, True, ''))
        self.assertEqual(FooterSettings.current(), row)
        self.assertEqual(row.version, row.updated_at.isoformat())
        with self.assertRaises(IntegrityError), transaction.atomic():
            FooterSettings.objects.create(pk=2)
```

- [ ] **Step 2: Run and see them fail**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.settings.tests.test_footer --noinput`
Expected: `ImportError: cannot import name 'footer'`.

- [ ] **Step 3: Create `apps/dashboard/settings/footer.py`**

```python
"""Rules for the storefront footer's content: which icons and social networks exist, and how the stored JSON is
checked. Every value goes into the eggs footer template, which autoescapes it; these rules keep it to plain,
bounded text and https links."""
import re
from urllib.parse import urlparse

from django.core.exceptions import ValidationError
from django.utils.translation import gettext as _

MAX_FEATURES = 4
TITLE_MAX = 60
TEXT_MAX = 120
URL_MAX = 500
COPYRIGHT_MAX = 200

# Cartzilla icons the eggs theme ships (class czi-<name>). Staff pick from these; never a free class string.
FEATURE_ICONS = ['rocket', 'delivery', 'truck', 'currency-exchange', 'support', 'card', 'security-check', 'gift',
                 'store', 'discount']

# (key, label, icon), in storefront order. No TikTok: the theme has no icon for it.
SOCIAL_NETWORKS = [
    ('facebook', 'Facebook', 'facebook'),
    ('instagram', 'Instagram', 'instagram'),
    ('x', 'X', 'twitter'),
    ('youtube', 'YouTube', 'youtube'),
    ('pinterest', 'Pinterest', 'pinterest'),
    ('linkedin', 'LinkedIn', 'linkedin'),
]
SOCIAL_KEYS = [key for key, _label, _icon in SOCIAL_NETWORKS]

FEATURE_KEYS = {'icon', 'title', 'text'}
CONTROL_CHARS = re.compile(r'[\x00-\x1f\x7f]')


def _line(value, limit):
    """One stripped line of text of at most `limit` characters."""
    if not isinstance(value, str):
        raise ValidationError(_('Enter text.'))
    value = value.strip()
    if CONTROL_CHARS.search(value):
        raise ValidationError(_('Use a single line of text.'))
    if len(value) > limit:
        raise ValidationError(_('Use at most %(limit)d characters.') % {'limit': limit})
    return value


def clean_features(value):
    """A list of at most MAX_FEATURES boxes, each exactly {icon, title, text}. Returns the cleaned list."""
    if not isinstance(value, list):
        raise ValidationError(_('Send a list of boxes.'))
    if len(value) > MAX_FEATURES:
        raise ValidationError(_('Add at most %(max)d boxes.') % {'max': MAX_FEATURES})
    cleaned = []
    for number, box in enumerate(value, start=1):
        if not isinstance(box, dict) or set(box) != FEATURE_KEYS:
            raise ValidationError(_('Box %(number)d: send an icon, a title and a text.') % {'number': number})
        if box['icon'] not in FEATURE_ICONS:
            raise ValidationError(_('Box %(number)d: choose an icon from the list.') % {'number': number})
        try:
            title, text = _line(box['title'], TITLE_MAX), _line(box['text'], TEXT_MAX)
        except ValidationError as error:
            raise ValidationError(_('Box %(number)d: %(error)s') % {'number': number, 'error': error.messages[0]})
        if not title:
            raise ValidationError(_('Box %(number)d: enter a title.') % {'number': number})
        cleaned.append({'icon': box['icon'], 'title': title, 'text': text})
    return cleaned


def _https_url(value):
    if (not isinstance(value, str) or not value or len(value) > URL_MAX or value != value.strip()
            or ' ' in value or '\\' in value or CONTROL_CHARS.search(value)):
        return None
    try:
        parsed = urlparse(value)
        host = parsed.hostname
    except ValueError:
        return None
    if parsed.scheme != 'https' or not host or parsed.username is not None or parsed.password is not None:
        return None
    return value


def clean_social_links(value):
    """{network key: https URL} for known networks. Empty values are dropped; unknown keys are refused."""
    if not isinstance(value, dict):
        raise ValidationError(_('Send the links as an object.'))
    if set(value) - set(SOCIAL_KEYS):
        raise ValidationError(_('Unknown social network.'))
    cleaned = {}
    for key, label, _icon in SOCIAL_NETWORKS:
        url = value.get(key)
        if url in (None, ''):
            continue
        if _https_url(url) is None:
            raise ValidationError(_('%(network)s: enter a link starting with https://.') % {'network': label})
        cleaned[key] = url
    return cleaned


def clean_copyright(value):
    return _line(value, COPYRIGHT_MAX)
```

- [ ] **Step 4: Add the model.** Append to `apps/dashboard/settings/models.py`:

```python
class FooterSettings(models.Model):
    """What the storefront footer shows apart from its links (those come from the footer menu). One row per
    store (pk 1). Values are checked by apps.dashboard.settings.footer before they are saved."""
    SINGLETON_PK = 1

    show_account_links = models.BooleanField(_('Show account links'), default=True)
    features = models.JSONField(_('Promise boxes'), default=list, blank=True)
    social_links = models.JSONField(_('Social links'), default=dict, blank=True)
    show_contact = models.BooleanField(_('Show contact details'), default=False)
    show_payment_methods = models.BooleanField(_('Show payment methods'), default=True)
    copyright_text = models.CharField(_('Copyright text'), max_length=200, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.CheckConstraint(condition=Q(pk=1), name='settings_footer_singleton')]

    def __str__(self):
        return 'Footer settings'

    @property
    def version(self):
        """Opaque token the footer page sends back to detect concurrent changes."""
        return self.updated_at.isoformat()

    @classmethod
    def current(cls):
        """The store's footer settings, or None when none have been saved yet."""
        return cls.objects.filter(pk=cls.SINGLETON_PK).first()
```

- [ ] **Step 5: Generate the migration**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py makemigrations settings --name footer_settings`
Expected: `0010_footer_settings.py` with one `CreateModel` (`FooterSettings`, including the `settings_footer_singleton` constraint), depending on `0009_setting_editor_fields`. Nothing else.

- [ ] **Step 6: Run the tests**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.settings.tests.test_footer --noinput`
Expected: `OK`.

- [ ] **Step 7: Commit**

```bash
git add apps/dashboard/settings/footer.py apps/dashboard/settings/models.py apps/dashboard/settings/migrations/0010_footer_settings.py apps/dashboard/settings/tests/test_footer.py
git commit -m "feat(settings): footer settings model and content rules"
```

---

### Task 5: Footer services (save, serialize, storefront dict)

**Files:**
- Create: `apps/dashboard/settings/footer_services.py`
- Test: `apps/dashboard/settings/tests/test_footer_services.py`

**Interfaces:**
- Consumes: `footer.clean_*`, `footer.SOCIAL_NETWORKS`, `FooterSettings` (Task 4); `services._require_staff(user)`, `services.audit(action, user, fields)` from `apps/dashboard/settings/services.py`; `InvalidData`, `ConflictError` from `apps/dashboard/ajax.py`.
- Produces:
  - `FIELDS` (the six editable names), `DEFAULTS: dict`.
  - `serialize_footer(row) -> dict` with `version` (None when unsaved) plus the six fields.
  - `save_footer(data, user) -> FooterSettings`. Creates when `data['version'] is None`, otherwise updates; only fields present change. Raises `PermissionDenied`, `InvalidData`, or `StaleFooterError` (409). Audit actions `footer_created` / `footer_updated`. Deletes the storefront cache entry on commit.
  - `cache_key() -> 'store-footer:<schema>'`.
  - `storefront_footer() -> dict`: the six fields plus `social: [{'key', 'label', 'icon', 'url'}]` in registry order; cached 15 minutes.

- [ ] **Step 1: Write the failing tests** (`apps/dashboard/settings/tests/test_footer_services.py`)

```python
from django.contrib.auth.models import AnonymousUser
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.db import connection

from apps.dashboard.ajax import InvalidData
from apps.dashboard.settings import footer_services
from apps.dashboard.settings.models import FooterSettings
from apps.dashboard.settings.tests.utils import TenantTestCase, make_user

BOX = {'icon': 'delivery', 'title': 'ACME-TEST Delivery', 'text': ''}
DEFAULTS = {'show_account_links': True, 'features': [], 'social_links': {}, 'show_contact': False,
            'show_payment_methods': True, 'copyright_text': ''}


class FooterServiceTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.user = make_user('acme-test-staff', staff=True)

    def test_serialize_defaults_when_nothing_is_saved(self):
        self.assertEqual(footer_services.serialize_footer(None), dict(DEFAULTS, version=None))

    def test_first_save_creates_then_later_saves_update(self):
        row = footer_services.save_footer({'version': None, 'copyright_text': ' ACME-TEST © '}, self.user)
        self.assertEqual(FooterSettings.current().copyright_text, 'ACME-TEST ©')
        footer_services.save_footer({'version': row.version, 'features': [BOX], 'show_contact': True}, self.user)
        saved = FooterSettings.current()
        self.assertEqual((saved.features, saved.show_contact, saved.copyright_text), ([BOX], True, 'ACME-TEST ©'))

    def test_wrong_version_is_a_conflict(self):
        row = footer_services.save_footer({'version': None}, self.user)
        with self.assertRaises(footer_services.StaleFooterError):
            footer_services.save_footer({'version': None}, self.user)
        with self.assertRaises(footer_services.StaleFooterError):
            footer_services.save_footer({'version': 'stale', 'copyright_text': 'ACME-TEST'}, self.user)
        self.assertEqual(FooterSettings.current().version, row.version)

    def test_invalid_data_writes_nothing(self):
        with self.assertRaises(InvalidData) as ctx:
            footer_services.save_footer({'version': None, 'social_links': {'facebook': 'http://example.test/'},
                                         'show_contact': 'yes'}, self.user)
        self.assertEqual(set(ctx.exception.errors), {'social_links', 'show_contact'})
        self.assertFalse(FooterSettings.objects.exists())

    def test_non_staff_are_denied(self):
        inactive = make_user('acme-test-inactive', staff=True)
        inactive.is_active = False
        inactive.save()
        for user in [None, AnonymousUser(), make_user('acme-test-customer'), inactive]:
            with self.subTest(user=user):
                with self.assertRaises(PermissionDenied):
                    footer_services.save_footer({'version': None}, user)
        self.assertFalse(FooterSettings.objects.exists())

    def test_audit_has_field_names_only(self):
        with self.assertLogs('primzel.audit', 'INFO') as logs:
            footer_services.save_footer(
                {'version': None, 'social_links': {'x': 'https://example.test/acme-test-handle'}}, self.user)
        self.assertIn('settings_audit action=footer_created fields=social_links', logs.output[0])
        self.assertNotIn('acme-test-handle', logs.output[0])

    def test_unchanged_update_writes_nothing(self):
        row = footer_services.save_footer({'version': None, 'show_contact': True}, self.user)
        with self.assertNoLogs('primzel.audit', 'INFO'):
            same = footer_services.save_footer({'version': row.version, 'show_contact': True}, self.user)
        self.assertEqual(same.version, row.version)

    def test_cache_key_is_per_store(self):
        self.assertEqual(footer_services.cache_key(), 'store-footer:{}'.format(connection.schema_name))

    def test_storefront_footer_is_cached_and_refreshed_after_a_save(self):
        self.assertEqual(footer_services.storefront_footer(), dict(DEFAULTS, social=[]))
        with self.captureOnCommitCallbacks(execute=True):
            footer_services.save_footer(
                {'version': None, 'social_links': {'x': 'https://example.test/acme-test/x',
                                                   'facebook': 'https://example.test/acme-test/fb'}}, self.user)
        self.assertEqual(footer_services.storefront_footer()['social'], [
            {'key': 'facebook', 'label': 'Facebook', 'icon': 'facebook', 'url': 'https://example.test/acme-test/fb'},
            {'key': 'x', 'label': 'X', 'icon': 'twitter', 'url': 'https://example.test/acme-test/x'}])

    def test_broken_stored_json_drops_only_that_block(self):
        FooterSettings.objects.create(pk=1, copyright_text='ACME-TEST ©',
                                      features=[{'icon': 'not-allowed', 'title': 'ACME-TEST', 'text': ''}],
                                      social_links={'facebook': 'javascript:alert(1)'})
        with self.assertLogs('apps.dashboard.settings.footer_services', 'WARNING'):
            data = footer_services.storefront_footer()
        self.assertEqual((data['features'], data['social'], data['copyright_text']), ([], [], 'ACME-TEST ©'))
```

- [ ] **Step 2: Run and see them fail**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.settings.tests.test_footer_services --noinput`
Expected: `ImportError: cannot import name 'footer_services'`.

- [ ] **Step 3: Create `apps/dashboard/settings/footer_services.py`**

```python
"""Reads and writes for the storefront footer settings. Same rules as the store settings: staff only, every
write sends the version the page last saw (409 on mismatch), and the audit line names fields, never values.

The storefront reads the footer through storefront_footer(): a plain dict cached per store and dropped from the
cache when a save commits.
"""
import copy
import logging

from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.utils.translation import gettext as _, gettext_lazy

from apps.dashboard.ajax import ConflictError, InvalidData
from apps.dashboard.settings import footer
from apps.dashboard.settings.models import FooterSettings
from apps.dashboard.settings.services import _require_staff, audit

logger = logging.getLogger(__name__)

CACHE_TIMEOUT = 15 * 60
FIELDS = ['show_account_links', 'features', 'social_links', 'show_contact', 'show_payment_methods', 'copyright_text']
BOOLEAN_FIELDS = {'show_account_links', 'show_contact', 'show_payment_methods'}
CLEANERS = {'features': footer.clean_features, 'social_links': footer.clean_social_links,
            'copyright_text': footer.clean_copyright}
DEFAULTS = {'show_account_links': True, 'features': [], 'social_links': {}, 'show_contact': False,
            'show_payment_methods': True, 'copyright_text': ''}


class StaleFooterError(ConflictError):
    message = gettext_lazy('The footer was changed by someone else. Reload to see it; '
                           'your changes have not been saved.')


def cache_key():
    return 'store-footer:{}'.format(connection.schema_name)


def serialize_footer(row):
    """What the footer page shows. `version` is None until the footer is first saved."""
    if row is None:
        return dict(copy.deepcopy(DEFAULTS), version=None)
    return dict({name: copy.deepcopy(getattr(row, name)) for name in FIELDS}, version=row.version)


def _clean(data):
    """The editable fields present in `data`, cleaned. Raises InvalidData with every field's error."""
    changes, errors = {}, {}
    for name in FIELDS:
        if name not in data:
            continue
        value = data[name]
        if name in BOOLEAN_FIELDS:
            if isinstance(value, bool):
                changes[name] = value
            else:
                errors[name] = [_('Send true or false.')]
            continue
        try:
            changes[name] = CLEANERS[name](value)
        except ValidationError as error:
            errors[name] = error.messages
    if errors:
        raise InvalidData(errors)
    return changes


def save_footer(data, user):
    """Create the footer settings (when data['version'] is None) or update them. Returns the saved row."""
    _require_staff(user)
    changes = _clean(data)
    version = data.get('version')
    with transaction.atomic():
        row = FooterSettings.objects.select_for_update().filter(pk=FooterSettings.SINGLETON_PK).first()
        if version is None:
            if row is not None:
                raise StaleFooterError()
            row, action, changed = FooterSettings(pk=FooterSettings.SINGLETON_PK), 'footer_created', list(changes)
        else:
            if row is None or version != row.version:
                raise StaleFooterError()
            action = 'footer_updated'
            changed = [name for name, value in changes.items() if getattr(row, name) != value]
            if not changed:
                return row
        for name, value in changes.items():
            setattr(row, name, value)
        try:
            with transaction.atomic():
                row.save(force_insert=action == 'footer_created')
        except IntegrityError:
            # Another staff user created the footer settings at the same moment.
            raise StaleFooterError()
        transaction.on_commit(lambda: cache.delete(cache_key()))
    audit(action, user, changed)
    return row


def storefront_footer():
    """The footer settings for templates, with `social` as [{key, label, icon, url}] in display order. Stored
    JSON that fails the rules (for example after a manual database edit) drops only that block, with a warning."""
    key = cache_key()
    data = cache.get(key)
    if data is not None:
        return data
    data = serialize_footer(FooterSettings.current())
    del data['version']
    for name in ('features', 'social_links'):
        try:
            data[name] = CLEANERS[name](data[name])
        except ValidationError:
            logger.warning('store footer: stored %s skipped as invalid schema=%s', name, connection.schema_name)
            data[name] = copy.deepcopy(DEFAULTS[name])
    data['social'] = [{'key': network, 'label': label, 'icon': icon, 'url': data['social_links'][network]}
                      for network, label, icon in footer.SOCIAL_NETWORKS if network in data['social_links']]
    cache.set(key, data, CACHE_TIMEOUT)
    return data
```

- [ ] **Step 4: Run the tests**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.settings.tests.test_footer_services --noinput`
Expected: `OK`.

- [ ] **Step 5: Commit**

```bash
git add apps/dashboard/settings/footer_services.py apps/dashboard/settings/tests/test_footer_services.py
git commit -m "feat(settings): footer settings service with version lock, audit and storefront cache"
```

---

### Task 6: "Storefront footer" dashboard page

**Files:**
- Modify: `apps/dashboard/settings/views.py`, `apps/dashboard/settings/apps.py`
- Create: `apps/dashboard/settings/templates/settings/dashboard/footer_settings.html`
- Create: `apps/dashboard/settings/static/settings/footer-settings.js`
- Modify: `e_store_primzel/settings/base.py` (Settings nav children)
- Test: `apps/dashboard/settings/tests/test_footer_views.py`; modify `tests/test_views.py` (`NavigationTests`)

**Interfaces:**
- Consumes: `footer_services.serialize_footer`, `save_footer`; `footer` registries; `FooterSettings.current()`; `Menu.is_footer`.
- Produces: URL names `dashboard:store_settings:store-settings-footer` (GET page, POST JSON save) and `dashboard:store_settings:store-settings-footer-data` (GET JSON).

- [ ] **Step 1: Write the failing tests** (`apps/dashboard/settings/tests/test_footer_views.py`)

```python
from django.urls import reverse
from django_tenants.test.client import TenantClient

from apps.dashboard.settings.models import FooterSettings
from apps.dashboard.settings.tests.test_views import NS, ViewTestCase
from apps.dashboard.settings.tests.utils import make_user


class FooterAccessTests(ViewTestCase):
    def test_non_staff_and_partner_dashboard_users_are_denied(self):
        for user in (make_user('acme-test-customer'), make_user('acme-test-partner', partner_dashboard=True)):
            self.client.force_login(user)
            for name in ('store-settings-footer', 'store-settings-footer-data'):
                with self.subTest(user=user.username, get=name):
                    self.assertEqual(self.client.get(reverse(NS + name)).status_code, 403)
            self.assertEqual(self.post_json('store-settings-footer', {'version': None}).status_code, 403)
        self.assertFalse(FooterSettings.objects.exists())

    def test_csrf_is_enforced(self):
        client = TenantClient(self.tenant, enforce_csrf_checks=True)
        client.force_login(self.staff)
        response = self.post_json('store-settings-footer', {'version': None}, client=client)
        self.assertEqual(response.status_code, 403)
        self.assertFalse(FooterSettings.objects.exists())


class FooterPageTests(ViewTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.staff)

    def test_page_lists_icons_networks_and_the_menu_link(self):
        page = self.client.get(reverse(NS + 'store-settings-footer'))
        self.assertContains(page, 'id="footer-settings-config"')
        self.assertContains(page, 'name="social_linkedin"')
        self.assertContains(page, '<option value="security-check">')
        self.assertContains(page, reverse('dashboard:configurable_menu:menu-list'))

    def test_data_save_conflict_and_errors(self):
        data = self.client.get(reverse(NS + 'store-settings-footer-data')).json()
        self.assertIsNone(data['version'])
        saved = self.post_json('store-settings-footer', {
            'version': None, 'features': [{'icon': 'delivery', 'title': 'ACME-TEST', 'text': ''}]})
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(saved.json()['features'][0]['title'], 'ACME-TEST')
        self.assertEqual(self.post_json('store-settings-footer', {'version': None}).status_code, 409)
        bad = self.post_json('store-settings-footer', {'version': saved.json()['version'],
                                                       'social_links': {'x': 'http://example.test/'}})
        self.assertEqual(bad.status_code, 400)
        self.assertIn('social_links', bad.json()['errors'])
```

In `tests/test_views.py`, `NavigationTests.test_store_settings_is_first_under_settings_for_staff` becomes:

```python
    def test_store_settings_and_footer_come_first_under_settings_for_staff(self):
        self.assertEqual(self.settings_children(self.staff)[:3],
                         [NS + 'store-settings', NS + 'store-settings-footer',
                          'dashboard:dashboard_banners:banner-list'])
```

- [ ] **Step 2: Run and see them fail**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.settings.tests.test_footer_views apps.dashboard.settings.tests.test_views.NavigationTests --noinput`
Expected: `NoReverseMatch` for `store-settings-footer`.

- [ ] **Step 3: Views.** In `apps/dashboard/settings/views.py` add imports:

```python
from oscar.core.loading import get_model

from apps.dashboard.settings import footer, footer_services
from apps.dashboard.settings.models import FooterSettings, Setting
```

(replace the existing `from apps.dashboard.settings.models import Setting`), and append:

```python
FOOTER_TEMPLATE = 'settings/dashboard/footer_settings.html'
Menu = get_model('configurable_menu', 'PartnerConfigurableMenu')


def footer_strings():
    return {
        'saved': _('Footer saved'),
        'fixErrors': _('Please fix the highlighted fields.'),
        'forbidden': _('You are not allowed to change the footer.'),
        'failed': _('Something went wrong. Please try again.'),
        'loadFailed': _("Couldn't load the footer settings. Reload the page to try again."),
    }


class FooterSettingsView(JsonApiView):
    """GET: the page. POST (JSON): save the footer settings; creates them when `version` is null."""
    http_method_names = ['get', 'post']

    def get(self, request):
        return render(request, FOOTER_TEMPLATE, {
            'icons': footer.FEATURE_ICONS,
            'networks': footer.SOCIAL_NETWORKS,
            'max_features': footer.MAX_FEATURES,
            'title_max': footer.TITLE_MAX,
            'text_max': footer.TEXT_MAX,
            'url_max': footer.URL_MAX,
            'copyright_max': footer.COPYRIGHT_MAX,
            'footer_menu': Menu.objects.filter(is_footer=True).first(),
            'strings': footer_strings(),
            'config': {'icons': footer.FEATURE_ICONS, 'networks': footer.SOCIAL_KEYS,
                       'maxFeatures': footer.MAX_FEATURES},
        })

    def handle(self, request, data):
        return footer_services.serialize_footer(footer_services.save_footer(data, request.user))


class FooterDataView(StaffRequiredMixin, View):
    http_method_names = ['get']

    def get(self, request):
        return JsonResponse(footer_services.serialize_footer(FooterSettings.current()))
```

- [ ] **Step 4: URLs.** In `SettingsConfig.get_urls` add to `urls`:

```python
            path('footer/', views.FooterSettingsView.as_view(), name='store-settings-footer'),
            path('footer/data/', views.FooterDataView.as_view(), name='store-settings-footer-data'),
```

- [ ] **Step 5: Navigation.** In `e_store_primzel/settings/base.py`, in the Settings `children` list, insert right after the Store settings entry:

```python
            {
                'label': _('Storefront footer'),
                'url_name': 'dashboard:store_settings:store-settings-footer',
            },
```

- [ ] **Step 6: Template** `apps/dashboard/settings/templates/settings/dashboard/footer_settings.html`

```django
{% extends 'oscar/dashboard/layout.html' %}
{% load i18n static %}

{% block title %}{% trans "Storefront footer" %} | {{ block.super }}{% endblock %}

{% block breadcrumbs %}
    <nav aria-label="breadcrumb">
        <ol class="breadcrumb">
            <li class="breadcrumb-item"><a href="{% url 'dashboard:index' %}">{% trans "Dashboard" %}</a></li>
            <li class="breadcrumb-item active" aria-current="page">{% trans "Storefront footer" %}</li>
        </ol>
    </nav>
{% endblock %}

{% block headertext %}{% trans "Storefront footer" %}{% endblock %}

{% block dashboard_content %}
<div id="footer-settings"
     data-data-url="{% url 'dashboard:store_settings:store-settings-footer-data' %}"
     data-save-url="{% url 'dashboard:store_settings:store-settings-footer' %}">
    {% csrf_token %}
    <div class="alert" data-role="toast" role="status" aria-live="polite" hidden></div>
    <div class="alert alert-warning d-flex align-items-center" data-role="stale" role="alert" hidden>
        <span class="mr-auto">{% trans "The footer was changed by someone else. Reload to see it; your changes have not been saved." %}</span>
        <button type="button" class="btn btn-sm btn-warning ml-3" data-action="reload">{% trans "Reload" %}</button>
    </div>

    <form data-role="form" novalidate>
        <div class="card mb-3">
            <div class="card-header">{% trans "Links" %}</div>
            <div class="card-body">
                {% if footer_menu %}
                    <p class="mb-0">{% blocktrans with title=footer_menu.title %}Footer links come from the menu "{{ title }}".{% endblocktrans %}
                        <a href="{{ footer_menu.get_absolute_url }}">{% trans "Edit the footer menu" %}</a></p>
                {% else %}
                    <p class="mb-0">{% trans "No footer menu yet. On the navigation menus page, choose \"Use in footer\" for a menu." %}
                        <a href="{% url 'dashboard:configurable_menu:menu-list' %}">{% trans "Navigation menus" %}</a></p>
                {% endif %}
            </div>
        </div>

        <div class="card mb-3">
            <div class="card-header d-flex align-items-center">
                <span class="mr-auto">{% trans "Promise boxes" %}</span>
                <button type="button" class="btn btn-sm btn-outline-primary" data-action="add-feature">+ {% trans "Add box" %}</button>
            </div>
            <div class="card-body">
                <p class="small text-muted">{% blocktrans %}Up to {{ max_features }} short promises, such as delivery or returns. Only add promises your store keeps.{% endblocktrans %}</p>
                <div data-role="features"></div>
                <div class="invalid-feedback d-block" data-error-for="features"></div>
            </div>
        </div>

        <div class="card mb-3">
            <div class="card-header">{% trans "Social links" %}</div>
            <div class="card-body">
                {% for key, label, icon in networks %}
                    <div class="form-group">
                        <label for="social-{{ key }}">{{ label }}</label>
                        <input type="url" id="social-{{ key }}" name="social_{{ key }}" class="form-control" maxlength="{{ url_max }}" placeholder="https://">
                    </div>
                {% endfor %}
                <small class="form-text text-muted">{% trans "Links must start with https://. Only networks with a link are shown." %}</small>
                <div class="invalid-feedback d-block" data-error-for="social_links"></div>
            </div>
        </div>

        <div class="card mb-3">
            <div class="card-header">{% trans "Other blocks" %}</div>
            <div class="card-body">
                <div class="custom-control custom-checkbox">
                    <input type="checkbox" class="custom-control-input" id="show-account-links" name="show_account_links">
                    <label class="custom-control-label" for="show-account-links">{% trans "Account links for signed-in customers" %}</label>
                </div>
                <div class="custom-control custom-checkbox">
                    <input type="checkbox" class="custom-control-input" id="show-contact" name="show_contact">
                    <label class="custom-control-label" for="show-contact">{% trans "Support phone and sender email from Store settings" %}</label>
                </div>
                <div class="custom-control custom-checkbox mb-3">
                    <input type="checkbox" class="custom-control-input" id="show-payment-methods" name="show_payment_methods">
                    <label class="custom-control-label" for="show-payment-methods">{% trans "Names of the payment methods you accept" %}</label>
                </div>
                <div class="form-group mb-0">
                    <label for="copyright-text">{% trans "Copyright line" %} <small class="text-muted">{% trans "(optional)" %}</small></label>
                    <input type="text" id="copyright-text" name="copyright_text" class="form-control" maxlength="{{ copyright_max }}">
                    <small class="form-text text-muted">{% trans "Leave empty for \"© year store name. All rights reserved.\"" %}</small>
                    <div class="invalid-feedback d-block" data-error-for="copyright_text"></div>
                </div>
            </div>
        </div>
        <div class="invalid-feedback d-block mb-3" data-error-for="__all__"></div>
        <button type="button" class="btn btn-primary" data-action="save">{% trans "Save" %}</button>
    </form>

    <template id="footer-feature-template">
        <div class="form-row align-items-center border rounded p-2 mb-2" data-role="feature">
            <div class="col-md-3">
                <select class="form-control form-control-sm" data-name="icon" aria-label="{% trans 'Icon' %}">
                    {% for icon in icons %}<option value="{{ icon }}">{{ icon }}</option>{% endfor %}
                </select>
            </div>
            <div class="col-md-3">
                <input class="form-control form-control-sm" data-name="title" maxlength="{{ title_max }}" placeholder="{% trans 'Title' %}" aria-label="{% trans 'Title' %}">
            </div>
            <div class="col-md-4">
                <input class="form-control form-control-sm" data-name="text" maxlength="{{ text_max }}" placeholder="{% trans 'Text (optional)' %}" aria-label="{% trans 'Text' %}">
            </div>
            <div class="col-md-2 text-right">
                <button type="button" class="btn btn-sm btn-outline-secondary" data-action="feature-up" aria-label="{% trans 'Move up' %}">&uarr;</button>
                <button type="button" class="btn btn-sm btn-outline-danger" data-action="feature-remove" aria-label="{% trans 'Remove box' %}">&times;</button>
            </div>
        </div>
    </template>
</div>
{{ strings|json_script:"footer-settings-strings" }}
{{ config|json_script:"footer-settings-config" }}
{% endblock %}

{% block extrascripts %}
    {{ block.super }}
    <script src="{% static 'settings/footer-settings.js' %}"></script>
{% endblock %}
```

- [ ] **Step 7: Script** `apps/dashboard/settings/static/settings/footer-settings.js`

```js
/* Storefront footer page: load the footer settings, edit them and save them in one request.
   Uses jQuery, which the Oscar dashboard layout already loads. User content is only ever inserted with .val()
   or .text(). */
(function ($) {
  'use strict';

  $(function () {
    var $root = $('#footer-settings');
    if (!$root.length) { return; }
    var strings = JSON.parse(document.getElementById('footer-settings-strings').textContent);
    var config = JSON.parse(document.getElementById('footer-settings-config').textContent);
    var csrf = $root.find('input[name=csrfmiddlewaretoken]').val();
    var $form = $root.find('[data-role=form]');
    var $features = $root.find('[data-role=features]');
    var template = document.getElementById('footer-feature-template');
    var BOOLEANS = ['show_account_links', 'show_contact', 'show_payment_methods'];
    var version = null;
    var saving = false;

    function field(name) { return $form.find('[name="' + name + '"]'); }

    function toast(message, kind) {
      $root.find('[data-role=toast]').attr('class', 'alert alert-' + kind).text(message).prop('hidden', false);
    }

    function updateAddButton() {
      $root.find('[data-action=add-feature]').prop('disabled', $features.children().length >= config.maxFeatures);
    }

    function addFeature(box) {
      var $row = $(template.content.cloneNode(true)).children().first();
      $row.find('[data-name=icon]').val(box.icon || config.icons[0]);
      $row.find('[data-name=title]').val(box.title || '');
      $row.find('[data-name=text]').val(box.text || '');
      $features.append($row);
      updateAddButton();
    }

    function clearErrors() { $root.find('[data-error-for]').text(''); }

    function showErrors(errors) {
      Object.keys(errors).forEach(function (name) {
        var $target = $root.find('[data-error-for]').filter(function () { return $(this).data('errorFor') === name; });
        if (!$target.length) { $target = $root.find('[data-error-for=__all__]'); }
        $target.text(errors[name].join(' '));
      });
    }

    function fill(data) {
      version = data.version;
      $features.empty();
      data.features.forEach(addFeature);
      updateAddButton();
      config.networks.forEach(function (key) { field('social_' + key).val(data.social_links[key] || ''); });
      BOOLEANS.forEach(function (name) { field(name).prop('checked', data[name]); });
      field('copyright_text').val(data.copyright_text);
      clearErrors();
    }

    function values() {
      var social = {};
      config.networks.forEach(function (key) {
        var url = $.trim(field('social_' + key).val());
        if (url) { social[key] = url; }
      });
      var payload = {
        version: version,
        features: $features.children().map(function () {
          var $row = $(this);
          return {icon: $row.find('[data-name=icon]').val(), title: $row.find('[data-name=title]').val(),
                  text: $row.find('[data-name=text]').val()};
        }).get(),
        social_links: social,
        copyright_text: field('copyright_text').val()
      };
      BOOLEANS.forEach(function (name) { payload[name] = field(name).prop('checked'); });
      return payload;
    }

    function save() {
      if (saving) { return; }
      saving = true;
      clearErrors();
      $.ajax({url: $root.data('saveUrl'), method: 'POST', contentType: 'application/json', dataType: 'json',
              data: JSON.stringify(values()), headers: {'X-CSRFToken': csrf}})
        .done(function (data) { fill(data); toast(strings.saved, 'success'); })
        .fail(function (xhr) {
          if (xhr.status === 409) {
            $root.find('[data-role=stale]').prop('hidden', false);
          } else if (xhr.status === 400 && xhr.responseJSON) {
            showErrors(xhr.responseJSON.errors || {});
            toast(strings.fixErrors, 'danger');
          } else if (xhr.status === 403) {
            toast(strings.forbidden, 'danger');
          } else {
            toast(strings.failed, 'danger');
          }
        })
        .always(function () { saving = false; });
    }

    $root.on('click', '[data-action]', function () {
      var action = $(this).data('action');
      var $row = $(this).closest('[data-role=feature]');
      if (action === 'add-feature') {
        addFeature({});
      } else if (action === 'feature-remove') {
        $row.remove();
        updateAddButton();
      } else if (action === 'feature-up') {
        $row.prev().before($row);
      } else if (action === 'reload') {
        window.location.reload();
      } else if (action === 'save') {
        save();
      }
    });

    $.getJSON($root.data('dataUrl')).done(fill).fail(function () { toast(strings.loadFailed, 'danger'); });
  });
})(jQuery);
```

- [ ] **Step 8: Run the settings tests**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.settings --noinput`
Expected: `OK`.

- [ ] **Step 9: Check the page in a browser.** Open `/dashboard/settings/footer/` on a dev store as staff: add two boxes, move one up, set an X link, save, reload. The values must persist. Enter `http://example.test/` as a link and save: the error must appear under Social links.

- [ ] **Step 10: Commit**

```bash
git add apps/dashboard/settings e_store_primzel/settings/base.py
git commit -m "feat(settings): storefront footer dashboard page"
```

---

### Task 7: Render the configurable footer in the eggs theme

**Files:**
- Modify: `apps/dashboard/settings/context_processors.py`
- Create: `templates/eggs/templates/oscar/partials/footer.html`
- Modify: `templates/eggs/templates/oscar/egg-base.html` (replace the inline `<!-- Footer-->` … `</footer>` block)
- Modify: `templates/eggs/templates/oscar/layout.html` (delete line `{% include "oscar/partials/footer.html" %}` just before the final `{% endblock %}` of `layout`)
- Test: `apps/dashboard/settings/tests/test_footer_rendering.py`; modify `tests/test_context_processors.py`

**Interfaces:**
- Consumes: `footer_services.storefront_footer()` (Task 5), `{% footer_menu_tree %}` (Task 3), the existing context `setting`, `payment_methods`, `user`, `homepage_url`.
- Produces: context variable `footer` (dict from `storefront_footer()`) for every store page.

- [ ] **Step 1: Write the failing tests** (`apps/dashboard/settings/tests/test_footer_rendering.py`)

```python
"""The eggs footer partial. All data is obviously fake (ACME-TEST, example.test)."""
from pathlib import Path
from types import SimpleNamespace

from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.core.cache import cache
from django.template import Context, Engine, engines
from django.test import RequestFactory

from apps.dashboard.configurable_menu.tests.utils import make_item, make_menu
from apps.dashboard.settings import footer_services
from apps.dashboard.settings.tests.utils import TenantTestCase, make_setting, make_user

THEMES = Path(settings.BASE_DIR) / 'templates'
XSS = '<script>alert(1)</script>'


class EggsFooterTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        default = engines['django'].engine
        # The loader order the eggs theme uses: its own templates, then the shared ones, then the apps.
        self.engine = Engine(dirs=[str(THEMES / 'eggs' / 'templates'), str(THEMES)], app_dirs=True,
                             libraries=default.libraries, builtins=default.builtins)

    def render(self, footer=None, user=None, setting=None, payment_methods=()):
        request = RequestFactory().get('/')
        request.tenant = self.tenant
        request.user = user or AnonymousUser()
        context = Context({'request': request, 'user': request.user, 'setting': setting, 'homepage_url': '/',
                           'payment_methods': payment_methods,
                           'footer': footer_services.storefront_footer() if footer is None else footer})
        return self.engine.get_template('oscar/partials/footer.html').render(context)

    def footer(self, **fields):
        return dict(footer_services.storefront_footer(), **fields)

    def test_unconfigured_footer_has_no_demo_content(self):
        html = self.render(setting=make_setting())
        for demo in ('10000', 'Money back', 'list-manage.com', 'cards-alt.png', 'social-btn', '/tos/',
                     '/privacy-policy/', 'googletagmanager', 'czi-rocket'):
            self.assertNotIn(demo, html)
        self.assertEqual(html.count('<footer'), 1)
        self.assertIn('ACME-TEST Store. All rights reserved.', html)

    def test_promise_boxes_social_links_contact_and_payment_methods(self):
        html = self.render(
            footer=self.footer(features=[{'icon': 'delivery', 'title': 'ACME-TEST Delivery', 'text': 'ACME-TEST'}],
                               social=[{'key': 'x', 'label': 'X', 'icon': 'twitter',
                                        'url': 'https://example.test/acme-test/x'}],
                               show_contact=True),
            setting=make_setting(store_phone_number='+00 0000', store_from_email='shop@example.test'),
            payment_methods=[SimpleNamespace(title='ACME-TEST Cash on delivery')])
        self.assertIn('czi-delivery', html)
        self.assertIn('ACME-TEST Delivery', html)
        self.assertIn('href="https://example.test/acme-test/x" target="_blank" rel="noopener noreferrer"', html)
        self.assertIn('href="tel:+00 0000"', html)
        self.assertIn('href="mailto:shop@example.test"', html)
        self.assertIn('ACME-TEST Cash on delivery', html)

    def test_hidden_blocks_stay_hidden(self):
        html = self.render(footer=self.footer(show_contact=False, show_payment_methods=False),
                           setting=make_setting(store_phone_number='+00 0000'),
                           payment_methods=[SimpleNamespace(title='ACME-TEST Cash on delivery')])
        self.assertNotIn('tel:', html)
        self.assertNotIn('ACME-TEST Cash on delivery', html)

    def test_store_text_is_escaped(self):
        html = self.render(footer=self.footer(features=[{'icon': 'card', 'title': XSS, 'text': XSS}],
                                              copyright_text=XSS))
        self.assertNotIn(XSS, html)
        self.assertIn('&lt;script&gt;alert(1)&lt;/script&gt;', html)

    def test_account_links_for_signed_in_customers_unless_hidden(self):
        customer = make_user('acme-test-customer')
        self.assertIn('Order tracking', self.render(user=customer))
        self.assertNotIn('Order tracking', self.render())
        self.assertNotIn('Order tracking', self.render(user=customer, footer=self.footer(show_account_links=False)))

    def test_footer_menu_columns_and_bottom_links(self):
        menu = make_menu(title='ACME-TEST Footer')
        menu.make_footer()
        shop = make_item(menu, name='ACME-TEST Shop')
        make_item(menu, name='ACME-TEST Eggs', parent=shop, link_url='/acme-test/eggs/')
        make_item(menu, name='ACME-TEST Privacy', link_url='/acme-test/privacy/')
        html = self.render()
        self.assertIn('ACME-TEST Shop', html)
        self.assertIn('href="/acme-test/eggs/"', html)
        self.assertIn('href="/acme-test/privacy/"', html)

    def test_copyright_text_replaces_the_default_and_powered_by_stays(self):
        html = self.render(footer=self.footer(copyright_text='ACME-TEST © Sandbox'), setting=make_setting())
        self.assertIn('ACME-TEST © Sandbox', html)
        self.assertNotIn('All rights reserved', html)
        self.assertIn('Powered by', html)

    def test_renders_without_store_context(self):
        # The public schema's context processor adds no `setting` or `footer`.
        html = self.render(footer={})
        self.assertEqual(html.count('<footer'), 1)
        self.assertIn('All rights reserved', html)

    def test_eggs_pages_include_the_footer_once(self):
        base = self.engine.get_template('oscar/egg-base.html').source
        self.assertEqual(base.count('{% include "oscar/partials/footer.html" %}'), 1)
        self.assertNotIn('<footer', base)
        self.assertNotIn('partials/footer.html', self.engine.get_template('oscar/layout.html').source)
```

Note: "Powered by" always renders in these tests. A `RequestFactory` request has no `entitlements`, and `has_entitlement` denies by default (`apps/subscriptions/templatetags/subscription_tags.py`).

Add to `tests/test_context_processors.py` in `StoreContextProcessorTests`:

```python
    def test_store_schema_gets_the_footer(self):
        context = store(RequestFactory().get('/'))
        self.assertEqual(context['footer']['features'], [])
        self.assertEqual(context['footer']['social'], [])
```

- [ ] **Step 2: Run and see them fail**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.settings.tests.test_footer_rendering apps.dashboard.settings.tests.test_context_processors --noinput`
Expected: failures (Oscar's empty footer partial renders; no `footer` in context).

- [ ] **Step 3: Context processor.** `apps/dashboard/settings/context_processors.py`:

```python
from django.db import connection
from django_tenants.utils import get_public_schema_name

from apps.checkout.gateways import allowed_payment_methods
from apps.dashboard.settings.footer_services import storefront_footer
from apps.dashboard.settings.models import Setting


def store(request):
    # The public schema (platform admin) has no store settings or payment methods.
    if connection.schema_name == get_public_schema_name():
        return {}
    return {
        'setting': Setting.current(),
        'payment_methods': allowed_payment_methods(),
        'footer': storefront_footer(),
    }
```

- [ ] **Step 4: Footer partial** `templates/eggs/templates/oscar/partials/footer.html`

```django
{% load i18n image_tags menu_tags %}
{% comment %}
The storefront footer. Links come from the footer menu; everything else from the store's footer settings
(`footer`, see apps.dashboard.settings.footer_services). A block with nothing configured is not rendered.
No tracking, tag-manager or third-party scripts here: those load only through the integrations tags.
{% endcomment %}
{% footer_menu_tree as footer_menu %}
<!-- Footer-->
<footer class="bg-dark pt-5">
    {% if footer_menu.columns or footer.show_account_links and user.is_authenticated %}
    <div class="container">
        <div class="row pb-2">
            {% for column in footer_menu.columns %}
            <div class="col-md-3 col-sm-6">
                <div class="widget widget-links widget-light pb-2 mb-4">
                    <h3 class="widget-title text-light"><a class="text-light" href="{{ column.url }}"{% if column.new_tab %} target="_blank" rel="noopener noreferrer"{% endif %}>{{ column.label }}</a></h3>
                    <ul class="widget-list">
                        {% for link in column.children %}
                        <li class="widget-list-item"><a class="widget-list-link" href="{{ link.url }}"{% if link.new_tab %} target="_blank" rel="noopener noreferrer"{% endif %}>{{ link.label }}</a></li>
                        {% endfor %}
                    </ul>
                </div>
            </div>
            {% endfor %}
            {% if footer.show_account_links and user.is_authenticated %}
            <div class="col-md-3 col-sm-6">
                <div class="widget widget-links widget-light pb-2 mb-4">
                    <h3 class="widget-title text-light">{% trans "Account &amp; shipping info" %}</h3>
                    <ul class="widget-list">
                        <li class="widget-list-item"><a class="widget-list-link" href="{% url 'customer:profile-view' %}">{% trans "Your account" %}</a></li>
                        <li class="widget-list-item"><a class="widget-list-link" href="{% url 'customer:address-list' %}">{% trans "Address Book" %}</a></li>
                        <li class="widget-list-item"><a class="widget-list-link" href="{% url 'customer:email-list' %}">{% trans "Email History" %}</a></li>
                        <li class="widget-list-item"><a class="widget-list-link" href="{% url 'customer:order-list' %}">{% trans "Order tracking" %}</a></li>
                        <li class="widget-list-item"><a class="widget-list-link" href="{% url 'customer:alerts-list' %}">{% trans "Product Alerts" %}</a></li>
                        <li class="widget-list-item"><a class="widget-list-link" href="{% url 'customer:notifications-inbox' %}">{% trans "Notifications" %}</a></li>
                    </ul>
                </div>
            </div>
            {% endif %}
        </div>
    </div>
    {% endif %}
    <div class="pt-5 bg-darker">
        <div class="container">
            {% if footer.features %}
            <div class="row pb-3">
                {% for box in footer.features %}
                <div class="col-md-3 col-sm-6 mb-4">
                    <div class="media"><i class="czi-{{ box.icon }} text-primary" style="font-size: 2.25rem;" aria-hidden="true"></i>
                        <div class="media-body pl-3">
                            <h6 class="font-size-base text-light mb-1">{{ box.title }}</h6>
                            {% if box.text %}<p class="mb-0 font-size-ms text-light opacity-50">{{ box.text }}</p>{% endif %}
                        </div>
                    </div>
                </div>
                {% endfor %}
            </div>
            <hr class="hr-light pb-4 mb-3">
            {% endif %}
            <div class="row pb-2">
                <div class="col-md-6 text-center text-md-left mb-4">
                    <div class="text-nowrap mb-4">
                        {% if setting.logo %}
                        {% with image=setting.logo %}
                        {% oscar_thumbnail image.url 'x100' crop='center' quality=99 as thumb %}
                        <a href="{{ homepage_url }}" class="d-inline-block align-middle mt-n1 mr-3" style="min-width: 7rem;">
                            <img src="{{ thumb.url }}" class="d-block" width="117" alt="{{ setting.store_name }}">
                        </a>
                        {% endwith %}
                        {% elif setting %}
                        <a href="{{ homepage_url }}" class="d-inline-block align-middle mt-n1 mr-3 h5 text-light">{{ setting.store_name }}</a>
                        {% endif %}
                    </div>
                    {% if footer.show_contact and setting.store_phone_number or footer.show_contact and setting.store_from_email %}
                    <ul class="list-unstyled font-size-sm mb-3">
                        {% if setting.store_phone_number %}<li class="mb-1"><i class="czi-phone text-primary mr-2" aria-hidden="true"></i><a class="text-light" href="tel:{{ setting.store_phone_number }}">{{ setting.store_phone_number }}</a></li>{% endif %}
                        {% if setting.store_from_email %}<li><i class="czi-mail text-primary mr-2" aria-hidden="true"></i><a class="text-light" href="mailto:{{ setting.store_from_email }}">{{ setting.store_from_email }}</a></li>{% endif %}
                    </ul>
                    {% endif %}
                    {% if footer_menu.links %}
                    <div class="widget widget-links widget-light">
                        <ul class="widget-list d-flex flex-wrap justify-content-center justify-content-md-start">
                            {% for link in footer_menu.links %}
                            <li class="widget-list-item mr-4"><a class="widget-list-link" href="{{ link.url }}"{% if link.new_tab %} target="_blank" rel="noopener noreferrer"{% endif %}>{{ link.label }}</a></li>
                            {% endfor %}
                        </ul>
                    </div>
                    {% endif %}
                </div>
                <div class="col-md-6 text-center text-md-right mb-4">
                    {% if footer.social %}
                    <div class="mb-3">
                        {% for network in footer.social %}<a class="social-btn sb-light sb-{{ network.icon }} ml-2 mb-2" href="{{ network.url }}" target="_blank" rel="noopener noreferrer" aria-label="{{ network.label }}"><i class="czi-{{ network.icon }}" aria-hidden="true"></i></a>{% endfor %}
                    </div>
                    {% endif %}
                    {% if footer.show_payment_methods and payment_methods %}
                    <ul class="list-inline mb-0" aria-label="{% trans 'Payment methods' %}">
                        {% for method in payment_methods %}<li class="list-inline-item"><span class="badge badge-light">{{ method.title }}</span></li>{% endfor %}
                    </ul>
                    {% endif %}
                </div>
            </div>
            <div class="pb-4 font-size-xs text-light opacity-50 text-center text-md-left">
                {% if footer.copyright_text %}{{ footer.copyright_text }}{% else %}{% now "Y" as year %}{% blocktrans with store=setting.store_name|default:shop_name %}© {{ year }} {{ store }}. All rights reserved.{% endblocktrans %}{% endif %}
                {% include "subscriptions/powered_by.html" %}
            </div>
        </div>
    </div>
</footer>
```

- [ ] **Step 5: Wire it into the theme.** In `egg-base.html`, replace everything from the line `<!-- Footer-->` through the matching `</footer>` (the block that starts `<footer class="bg-dark pt-5">`) with:

```django
{% include "oscar/partials/footer.html" %}
```

In `templates/eggs/templates/oscar/layout.html`, delete the line `{% include "oscar/partials/footer.html" %}` (just before the final `{% endblock %}` of the `layout` block). It rendered Oscar's empty `<footer>` and would now render the eggs footer a second time.

- [ ] **Step 6: Run the settings tests and the integrations theme test**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.settings apps.dashboard.integrations --noinput`
Expected: `OK`. The integrations test `test_each_theme_chain_renders_head_and_body_once` renders `egg-base.html` with the new partial and must still find no GTM container and no `list-manage.com`.

- [ ] **Step 7: Check in a browser.** On an eggs dev store: with nothing configured, the footer shows only the store name, the copyright line and "Powered by", and the page has one `<footer>` element. After saving boxes, an X link and a footer menu, each block appears. The browser console shows no errors, and the network panel shows no requests to new hosts.

- [ ] **Step 8: Commit**

```bash
git add apps/dashboard/settings templates/eggs/templates/oscar/partials/footer.html templates/eggs/templates/oscar/egg-base.html templates/eggs/templates/oscar/layout.html
git commit -m "feat(eggs): render the configurable footer from the footer menu and footer settings"
```

---

### Task 8: Sandbox data for the footer

**Files:**
- Modify: `apps/sandbox/scenarios.py` (`FLAT_PAGES`, `MENUS`, new `FOOTER`)
- Modify: `apps/sandbox/seeders/menus.py` (`seed_menu`)
- Create: `apps/sandbox/seeders/footer.py`
- Modify: `apps/sandbox/seeders/__init__.py`
- Test: `apps/sandbox/tests/test_seed_footer.py`

**Interfaces:**
- Consumes: `Menu.make_footer()`, `FooterSettings`, `footer_services.cache_key()`, `build_footer_tree()`, `footer.clean_*`.
- Produces: seeder `footer` (depends on `menus`); scenario menu `ACME-TEST Footer menu`; `scenarios.FOOTER` dict.

- [ ] **Step 1: Write the failing tests** (`apps/sandbox/tests/test_seed_footer.py`)

```python
"""The footer seeder. Every value is obviously fake (ACME-TEST, example.test)."""
from oscar.core.loading import get_model

from apps.dashboard.configurable_menu.services import build_footer_tree
from apps.dashboard.settings import footer
from apps.dashboard.settings.models import FooterSettings
from apps.sandbox.seeders import resolve
from apps.sandbox.tests.test_seed_command import SandboxTestCase, seed

Menu = get_model('configurable_menu', 'PartnerConfigurableMenu')
FOOTER_MENU = 'ACME-TEST Footer menu'


class FooterSeedTests(SandboxTestCase):
    def test_dependencies(self):
        self.assertEqual([s.name for s in resolve(['footer'])], ['site', 'catalogue', 'menus', 'footer'])

    def test_seeds_the_footer_menu_and_settings(self):
        output = seed('--only', 'footer')
        menu = Menu.objects.get(title=FOOTER_MENU)
        self.assertTrue(menu.is_footer)
        tree = build_footer_tree(menu)
        self.assertEqual([c['label'] for c in tree['columns']], ['Shop', 'Help'])
        self.assertEqual([l['label'] for l in tree['links']], ['Privacy', 'Terms'])
        row = FooterSettings.current()
        self.assertEqual(footer.clean_features(row.features), row.features)
        self.assertEqual(footer.clean_social_links(row.social_links), row.social_links)
        self.assertTrue(row.copyright_text.startswith('ACME-TEST'))
        self.assertIn(FOOTER_MENU, output)

    def test_second_run_changes_nothing(self):
        seed('--only', 'footer')
        first = (Menu.objects.count(), FooterSettings.objects.count(), FooterSettings.current().features)
        seed('--only', 'footer')
        self.assertEqual((Menu.objects.count(), FooterSettings.objects.count(), FooterSettings.current().features),
                         first)

    def test_never_takes_over_the_store_own_footer(self):
        own = Menu.objects.create(title='Own footer (test)')
        own.make_footer()
        FooterSettings.objects.create(pk=1, copyright_text='Own copyright (test)')
        seed('--only', 'footer')
        own.refresh_from_db()
        self.assertTrue(own.is_footer)
        self.assertFalse(Menu.objects.get(title=FOOTER_MENU).is_footer)
        self.assertEqual(FooterSettings.current().copyright_text, 'Own copyright (test)')

    def test_reset_deletes_only_seeded_footer_settings(self):
        seed('--only', 'footer')
        seed('--only', 'footer', '--reset', '--yes')
        self.assertTrue(FooterSettings.current().copyright_text.startswith('ACME-TEST'))  # re-seeded after reset
        FooterSettings.objects.all().delete()
        FooterSettings.objects.create(pk=1, copyright_text='Own copyright (test)')
        from apps.sandbox.seeders.base import Context
        from apps.sandbox.seeders.footer import FooterSeeder
        FooterSeeder().reset(Context())
        self.assertEqual(FooterSettings.current().copyright_text, 'Own copyright (test)')
```

- [ ] **Step 2: Run and see them fail**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.sandbox.tests.test_seed_footer --noinput`
Expected: `CommandError` for the unknown seeder `footer`, or an import error.

- [ ] **Step 3: Scenarios.** In `apps/sandbox/scenarios.py`, extend `FLAT_PAGES`:

```python
FLAT_PAGES = [
    {'url': '/acme-test/about/', 'title': 'ACME-TEST About', 'minimal': False,
     'content': '<p>ACME-TEST synthetic page. Not real content.</p>', 'purpose': 'Menu link to a flat page'},
    {'url': '/acme-test/privacy/', 'title': 'ACME-TEST Privacy', 'minimal': True,
     'content': '<p>ACME-TEST synthetic page. Not a real policy.</p>', 'purpose': 'Footer bottom-row link'},
    {'url': '/acme-test/terms/', 'title': 'ACME-TEST Terms', 'minimal': True,
     'content': '<p>ACME-TEST synthetic page. Not real terms.</p>', 'purpose': 'Footer bottom-row link'},
]
```

Append to `MENUS` (after the Secondary menu):

```python
    {'title': 'ACME-TEST Footer menu', 'footer': True, 'minimal': True,
     'purpose': 'Footer menu: items with children are columns, items without are the bottom row', 'items': [
         item('Shop', ('category', 'Clothing'), 'Footer column heading', minimal=True, children=[
             item('Eggs', ('category', 'Eggs'), 'Footer column link', minimal=True),
             item('Hoodies', ('category', 'Hoodies'), 'Footer column link', minimal=True)]),
         item('Help', ('url', '/'), 'Second footer column', minimal=True, children=[
             item('Contact', ('url', '/'), 'Footer column link', minimal=True, children=[
                 item('Third level', ('url', '/'), 'Deeper than the footer shows: not rendered')])]),
         item('Privacy', ('page', '/acme-test/privacy/'), 'Bottom-row link', minimal=True),
         item('Terms', ('page', '/acme-test/terms/'), 'Bottom-row link', minimal=True),
     ]},
```

Add after `MENUS`:

```python
# Footer settings for the eggs footer. ``copyright_text`` starts with ACME-TEST: that is how the seeder knows the
# row is its own (it never changes or deletes a store's own footer settings).
FOOTER = {
    'copyright_text': 'ACME-TEST © Sandbox store. Not a real shop.',
    'show_account_links': True,
    'show_contact': True,
    'show_payment_methods': True,
    'features': [
        {'icon': 'delivery', 'title': 'ACME-TEST Delivery', 'text': 'Synthetic promise box. Not a real offer.'},
        {'icon': 'support', 'title': 'ACME-TEST Support', 'text': 'Synthetic promise box.'},
        {'icon': 'card', 'title': XSS_TEXT[:60], 'text': 'Title is escaped'},
    ],
    'social_links': {'facebook': 'https://example.test/acme-test/facebook',
                     'instagram': 'https://example.test/acme-test/instagram',
                     'x': 'https://example.test/acme-test/x'},
}
```

- [ ] **Step 4: Menus seeder.** In `MenusSeeder.seed_menu`, after the `if spec.get('primary'): …` block and before `menu.touch()`:

```python
        if spec.get('footer'):
            current = Menu.objects.filter(is_footer=True).exclude(pk=menu.pk).first()
            if current is None or current.title.startswith(PREFIX):
                if not menu.is_footer:
                    menu.make_footer()
            else:
                # The store has its own footer menu: never take over its real footer.
                status = 'not footer'
```

- [ ] **Step 5: Footer seeder** `apps/sandbox/seeders/footer.py`

```python
"""Footer settings for the eggs storefront footer. Never changes or deletes a store's own footer settings."""
from django.core.cache import cache

from apps.dashboard.settings.footer_services import cache_key
from apps.dashboard.settings.models import FooterSettings
from apps.sandbox import scenarios
from apps.sandbox.seeders.base import PREFIX, Seeder


class FooterSeeder(Seeder):
    name = 'footer'
    depends_on = ('menus',)

    def seed(self, ctx):
        row = FooterSettings.current()
        if row is not None and not row.copyright_text.startswith(PREFIX):
            ctx.manifest.add('footer', 'footer settings', 'store has its own footer settings', status='skipped')
            return
        FooterSettings.objects.update_or_create(pk=FooterSettings.SINGLETON_PK, defaults=dict(scenarios.FOOTER))
        cache.delete(cache_key())
        ctx.manifest.add('footer', 'footer settings', 'Promise boxes, social links, contact and payment labels')

    def reset(self, ctx):
        rows = FooterSettings.objects.filter(copyright_text__startswith=PREFIX)
        count = rows.count()
        rows.delete()
        cache.delete(cache_key())
        return {'footer settings': count}
```

- [ ] **Step 6: Register it.** In `apps/sandbox/seeders/__init__.py`, import `from apps.sandbox.seeders.footer import FooterSeeder` and add `FooterSeeder()` to `SEEDERS` right after `MenusSeeder()`.

- [ ] **Step 7: Run the sandbox tests**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.sandbox --noinput`
Expected: `OK`. If an existing test lists every menu or flat page and now sees the footer menu or the two new pages, update that expectation to include them. Do not loosen the check.

- [ ] **Step 8: Commit**

```bash
git add apps/sandbox
git commit -m "feat(sandbox): seed the footer menu and footer settings"
```

---

### Task 9: Full check

- [ ] **Step 1: Run every affected suite**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.configurable_menu apps.dashboard.settings apps.dashboard.integrations apps.sandbox --noinput`
Expected: `OK`.

- [ ] **Step 2: Migrations are complete**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py makemigrations --check --dry-run`
Expected: `No changes detected`.

- [ ] **Step 3: No demo or tracking content left in the eggs theme**

Run: `grep -rn -E "GTM-|googletagmanager|list-manage|cards-alt|Free delivery for all orders|/tos/|href=\"#\"><i class=\"czi-" templates/eggs/templates`
Expected: no output.

- [ ] **Step 4: Seed a dev store and look at it**

Run: `make dev.seed schema=<a dev schema> only=footer`
Then open the store: the footer shows the ACME-TEST columns (Shop, Help), the Privacy/Terms row, three boxes (the third title is shown escaped), three social buttons, contact details, payment labels, the ACME-TEST copyright and "Powered by". "Third level" is not shown.

- [ ] **Step 5: Update the spec status** if anything changed during implementation, then commit any fixes.

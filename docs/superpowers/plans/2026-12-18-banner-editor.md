# Interactive Banner Editor Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the form-based Banners dashboard pages with an interactive banner editor: a slide list you can reorder, a side panel for structured slide fields, image uploads, scheduling and a live preview. Make the storefront banner safe and schedule-aware. Spec: GitHub issue Primzel/ecom-platform#50 (approved).

**Architecture:**
- **Models:** the `banners` app keeps its two tables (`Banner`, `BannerImage` = a slide). Slides gain structured fields and reuse the menu item's link fields through a new abstract `LinkTargetMixin`.
- **Service layer:** `banners/services.py` holds every read and write (validation, version check, audit logging). Thin JSON views sit on top of it. They reuse staff-only AJAX helpers moved out of the menu app into `apps/dashboard/ajax.py`.
- **Editor:** a server-rendered page plus a jQuery script, built like the menu editor. It uses `jquery-sortable` and `select2`, which Oscar's dashboard layout already loads.
- **Storefront:** `{% render_banner slug %}` renders only live slides through an escaped `banners/banner.html`. The editor preview renders the same partial.

**Tech Stack:** Django 5.2, django-oscar 4.0, django-tenants 3.x, django-colorfield, Pillow, Bootstrap 4, jQuery, jquery-sortable 0.9, select2 4.

## Global Constraints

- No new Python or JS dependencies, and no JS build step.
- Banner pages and endpoints are **staff only**. Partner dashboard access must not grant them. Check in the URL config (`default_permissions = ['is_staff']`, `permissions_map = {}`) **and** in every view (`StaffRequiredMixin`, deny by default).
- Every slide lookup is scoped to the banner in the URL: `BannerImage.objects.get(pk=slide_id, banner=banner)`. A slide from another banner returns 404. A missing banner returns 404.
- Mutations are `POST` with a CSRF token. The JSON body is `{"version": "<banner version>", ...}`; image uploads are multipart. Errors come back as `{"errors": {"<field or __all__>": ["message", ...]}}`: 400 for invalid data, 409 for a stale version, 404 for unknown ids.
- The banner version is `Banner.updated_at.isoformat()`. Every slide mutation must send the version it last saw, and it bumps the version.
- Audit: one log line per change on logger `primzel.audit`: `banner_audit action=<action> banner_id=<id> slide_id=<id or -> user_id=<id> schema=<schema>`. **Never** text, file names or URLs.
- Slide text (heading, subheading, button text, alt text, legacy content) is plain text. It is escaped everywhere: DOM `.text()`/`.val()` in the dashboard, template auto-escaping on the storefront. **No `|safe`** in any banner template.
- Link URLs use `validate_menu_url`: `http(s)://host…` or a path starting with a single `/`.
- Uploads must be JPEG, PNG or WebP, at most 5 MB, and must open with Pillow. They are saved as `banners/<schema_name>/<uuid4 hex><ext>`.
- `USE_TZ = False` in this project, so all date-times are naive server time (`TIME_ZONE = 'UTC'`). Use `django.utils.timezone.now()`.
- The banner slug never changes after creation. Placements: `{'main-banner': 'Home page'}`.
- Synthetic test data must be obviously fake (`ACME-TEST …`, `example.test`).
- Do not delete `legacy_content` (that's a separate follow-up and needs confirmation). Do not delete uploaded files from storage.

## How to run things

The app runs in Docker. Code is mounted into the `com.oscar.store` container at `/src/backend`.

```bash
# tests for this feature
docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.tests apps.dashboard.banners apps.dashboard.configurable_menu --noinput
# one module
docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.banners.tests.test_models --noinput
# migrations
docker exec -w /src/backend com.oscar.store python3 manage.py makemigrations --check --dry-run
```

Tests use `apps.dashboard.banners.tests.utils.TenantTestCase`. It extends the menu app's `TenantTestCase` (the tenant fields this project requires) with a temporary media folder and local file storage, so tests never write to S3. Use `django_tenants.test.client.TenantClient(self.tenant)` for HTTP tests.

## File structure

| File | Responsibility |
|---|---|
| `apps/dashboard/ajax.py` (new) | `StaffRequiredMixin`, `JsonApiView`, `parse_json`, `optional_id`, `error_response`, `form_errors`, and the exceptions `InvalidData`, `ActionError`, `ConflictError` |
| `apps/dashboard/tests/__init__.py`, `test_ajax.py` (new) | Tests for the shared helpers |
| `apps/dashboard/configurable_menu/links.py` (new) | `validate_menu_url`, `URL_ERROR`, abstract `LinkTargetMixin` |
| `apps/dashboard/configurable_menu/models.py` | Uses the mixin; behaviour unchanged |
| `apps/dashboard/configurable_menu/services.py`, `views.py` | Import the shared helpers instead of defining them |
| `apps/dashboard/banners/models.py` | Banner timestamps/version; slide fields, `clean()`, `status()`, `is_live()`, upload path |
| `apps/dashboard/banners/legacy.py` (new) | `convert_legacy_html()`: old slide HTML → structured fields |
| `apps/dashboard/banners/migrations/0005_slide_editor_fields.py`, `0006_slide_content_data.py` (new) | Schema and data migrations |
| `apps/dashboard/banners/forms.py` | `BannerForm`, `SlideDataForm` (validation only) |
| `apps/dashboard/banners/services.py` (new) | Serialisation, banner and slide create/update/reorder/delete, images, version check, audit, `live_slides()`, `banner_summaries()` |
| `apps/dashboard/banners/templatetags/banner_tags.py` | `render_banner`: live slides only |
| `apps/dashboard/banners/templates/banners/banner.html` | Storefront carousel markup, escaped, with `<picture>` |
| `apps/dashboard/banners/views.py` | Staff-only pages, JSON API, image upload, preview, legacy redirects |
| `apps/dashboard/banners/apps.py` | URL patterns and permissions |
| `apps/dashboard/banners/templates/banners/dashboard/banner_list.html`, `banner_editor.html`, `banner_preview.html` (new) | Pages |
| `apps/dashboard/banners/static/banners/banner-list.js`, `banner-editor.js`, `copy-slug.js`, `banner-editor.css` (new) | Front-end behaviour |
| `apps/dashboard/banners/tests/` (new package) | `utils.py`, `test_models.py`, `test_legacy.py`, `test_services.py`, `test_banner_tags.py`, `test_views.py` |
| `e_store_primzel/settings/base.py` | Sidebar: one "Banners" entry |
| Removed | `banners/tables.py`, `banners/tests.py`, `banners/templates/banners/dashboard/{banner-listing,create-banners,slide-form,slide_confirm_delete}.html`, `banners/templates/banners/dashboard/partials/actions.html` |

---

### Task 1: Shared AJAX helpers for dashboard JSON endpoints

Move the menu app's staff-only JSON helpers to `apps/dashboard/ajax.py` and generalise the exceptions, so the banner app can reuse them. Menu behaviour must not change.

**Files:**
- Create: `apps/dashboard/ajax.py`
- Create: `apps/dashboard/tests/__init__.py` (empty), `apps/dashboard/tests/test_ajax.py`
- Modify: `apps/dashboard/configurable_menu/views.py` (top of file down to `class MenuListView`)
- Modify: `apps/dashboard/configurable_menu/services.py` (imports, exception classes, `_form_errors`)

**Interfaces:**
- Produces (in `apps.dashboard.ajax`):
  - `InvalidData(errors: dict[str, list[str]])`, which becomes a 400 response with those errors.
  - `ActionError(message)`, which becomes a 400 response with `{'__all__': [message]}`.
  - `ConflictError`, which becomes a 409 response with `{'__all__': [cls.message]}`. Subclasses set `message`.
  - Helper functions:
    - `StaffRequiredMixin`
    - `parse_json(request) -> dict`
    - `optional_id(value) -> int | None`
    - `error_response(message, status) -> JsonResponse`
    - `form_errors(form) -> dict[str, list[str]]`
  - `JsonApiView`: POST-only. Subclasses implement `handle(request, data, **url_kwargs) -> dict`. Any `ObjectDoesNotExist` becomes a 404.
- `configurable_menu.services` keeps exporting these names:
  - `InvalidData` (re-exported);
  - `MoveError(ActionError)`;
  - `StaleMenuError(ConflictError)`, with `message` 'This menu was changed by someone else; it has been reloaded.'

- [ ] **Step 1: Write the failing tests**

`apps/dashboard/tests/__init__.py`: empty file.

`apps/dashboard/tests/test_ajax.py`:

```python
import json

from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import BadRequest, ObjectDoesNotExist
from django.http import Http404
from django.test import RequestFactory, SimpleTestCase
from django.utils.translation import gettext_lazy

from apps.dashboard.ajax import (ActionError, ConflictError, InvalidData, JsonApiView, optional_id, parse_json)


class FakeUser:
    is_authenticated = True
    is_active = True

    def __init__(self, staff):
        self.is_staff = staff


class Conflict(ConflictError):
    message = gettext_lazy('ACME-TEST changed elsewhere.')


class RaisingView(JsonApiView):
    error = None

    def handle(self, request, data):
        if self.error is not None:
            raise self.error
        return {'echo': data}


class ParseJsonTests(SimpleTestCase):
    def setUp(self):
        self.factory = RequestFactory()

    def test_parses_objects_and_treats_empty_body_as_empty_object(self):
        self.assertEqual(parse_json(self.factory.post('/', data='{"a": 1}', content_type='application/json')), {'a': 1})
        self.assertEqual(parse_json(self.factory.post('/', data='', content_type='application/json')), {})

    def test_rejects_invalid_json_and_non_objects(self):
        for body in ('{nope', '[1, 2]', '"text"'):
            with self.subTest(body=body), self.assertRaises(BadRequest):
                parse_json(self.factory.post('/', data=body, content_type='application/json'))


class OptionalIdTests(SimpleTestCase):
    def test_values(self):
        self.assertIsNone(optional_id(None))
        self.assertIsNone(optional_id(''))
        self.assertEqual(optional_id('7'), 7)
        self.assertEqual(optional_id(7), 7)
        for bad in (True, 'x', [1]):
            with self.subTest(value=bad), self.assertRaises(BadRequest):
                optional_id(bad)


class JsonApiViewTests(SimpleTestCase):
    def call(self, error=None, staff=True, method='post'):
        request = getattr(RequestFactory(), method)('/', data=json.dumps({'k': 'v'}), content_type='application/json')
        request.user = FakeUser(staff) if staff is not None else AnonymousUser()
        return RaisingView.as_view(error=error)(request)

    def body(self, response):
        return json.loads(response.content.decode())

    def test_success_returns_handler_result(self):
        response = self.call()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.body(response), {'echo': {'k': 'v'}})

    def test_error_mapping(self):
        cases = [
            (InvalidData({'title': ['Required.']}), 400, {'errors': {'title': ['Required.']}}),
            (ActionError('ACME-TEST not allowed.'), 400, {'errors': {'__all__': ['ACME-TEST not allowed.']}}),
            (Conflict(), 409, {'errors': {'__all__': ['ACME-TEST changed elsewhere.']}}),
            (BadRequest('ACME-TEST bad.'), 400, {'errors': {'__all__': ['ACME-TEST bad.']}}),
        ]
        for error, status, body in cases:
            with self.subTest(error=type(error).__name__):
                response = self.call(error)
                self.assertEqual(response.status_code, status)
                self.assertEqual(self.body(response), body)

    def test_missing_objects_become_404(self):
        with self.assertRaises(Http404):
            self.call(ObjectDoesNotExist())

    def test_staff_only_and_post_only(self):
        from django.core.exceptions import PermissionDenied
        for staff in (False, None):
            with self.subTest(staff=staff), self.assertRaises(PermissionDenied):
                self.call(staff=staff)
        self.assertEqual(self.call(method='get').status_code, 405)
```

- [ ] **Step 2: Run the tests to confirm they fail**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.tests --noinput`
Expected: ERROR, `ModuleNotFoundError: No module named 'apps.dashboard.ajax'`.

- [ ] **Step 3: Create `apps/dashboard/ajax.py`**

```python
"""Shared helpers for the dashboard's staff-only JSON endpoints (navigation menus, banners)."""
import json

from django.core.exceptions import BadRequest, ObjectDoesNotExist, PermissionDenied
from django.http import Http404, JsonResponse
from django.utils.translation import gettext as _
from django.views import View


class InvalidData(Exception):
    """Field errors, {field: [messages]}. Returned as 400."""

    def __init__(self, errors):
        super().__init__('invalid data')
        self.errors = errors


class ActionError(Exception):
    """A request that can't be carried out, with a message for the user. Returned as 400."""


class ConflictError(Exception):
    """The object changed since the editor loaded it. Returned as 409. Subclasses set `message`."""
    message = ''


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


def form_errors(form):
    return {field: [str(message) for message in messages] for field, messages in form.errors.items()}


class JsonApiView(StaffRequiredMixin, View):
    """POST-only JSON endpoint. Subclasses implement handle(request, data, **url_kwargs) -> dict."""
    http_method_names = ['post']

    def post(self, request, *args, **kwargs):
        try:
            return JsonResponse(self.handle(request, parse_json(request), **kwargs))
        except BadRequest as error:
            return error_response(error, 400)
        except InvalidData as error:
            return JsonResponse({'errors': error.errors}, status=400)
        except ActionError as error:
            return error_response(error, 400)
        except ConflictError as error:
            return error_response(error.message, 409)
        except ObjectDoesNotExist:
            raise Http404

    def handle(self, request, data, **kwargs):
        raise NotImplementedError
```

- [ ] **Step 4: Point the menu services at the shared exceptions**

In `apps/dashboard/configurable_menu/services.py`:

1. Add this import below `from apps.dashboard.configurable_menu.forms import MenuForm, MenuItemDataForm`:

```python
from apps.dashboard.ajax import ActionError, ConflictError, InvalidData, form_errors  # noqa: F401 (InvalidData is re-exported)
```

2. Replace the three exception classes (`class InvalidData`, `class MoveError`, `class StaleMenuError`) with:

```python
class MoveError(ActionError):
    pass


class StaleMenuError(ConflictError):
    message = gettext_lazy('This menu was changed by someone else; it has been reloaded.')
```

3. Change `from django.utils.translation import gettext as _` to `from django.utils.translation import gettext as _, gettext_lazy`.

4. Replace the `_form_errors` function with an alias, so existing calls keep working:

```python
_form_errors = form_errors
```

- [ ] **Step 5: Point the menu views at the shared helpers**

In `apps/dashboard/configurable_menu/views.py`:

1. Delete `import json`, the `StaffRequiredMixin` class and the functions `parse_json`, `optional_id` and `error_response`. Also delete the `JsonApiView` class.
2. Change the Django imports to:

```python
from django.db.models import Count
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.utils.decorators import method_decorator
from django.utils.translation import gettext as _
from django.views import View
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.views.generic import DetailView, TemplateView
from oscar.core.loading import get_model

from apps.dashboard.ajax import JsonApiView, StaffRequiredMixin, error_response, optional_id
from apps.dashboard.configurable_menu import services
```

`ItemImageView` stays as it is. It still catches `services.InvalidData` and `services.StaleMenuError`, which keep working.

- [ ] **Step 6: Run the new tests and the whole menu suite**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.tests apps.dashboard.configurable_menu --noinput`
Expected: all tests PASS. The menu suite is unchanged, so passing it proves menu behaviour didn't change.

- [ ] **Step 7: Commit**

```bash
git add apps/dashboard/ajax.py apps/dashboard/tests apps/dashboard/configurable_menu/views.py apps/dashboard/configurable_menu/services.py
git commit -m "refactor(dashboard): shared staff-only JSON helpers for menus and banners (#50)"
```

---

### Task 2: Extract `LinkTargetMixin` from the menu item model

**Files:**
- Create: `apps/dashboard/configurable_menu/links.py`
- Modify: `apps/dashboard/configurable_menu/models.py` (whole file)
- Test: `apps/dashboard/configurable_menu/tests/test_models.py` (existing, must pass unchanged)

**Interfaces:**
- Produces (in `apps.dashboard.configurable_menu.links`):
  - `URL_ERROR`, and `validate_menu_url(value: str) -> None`.
  - `LinkTargetMixin`, an abstract `models.Model`:
    - Constants: `LINK_CATEGORY='category'`, `LINK_PRODUCT='product'`, `LINK_PAGE='page'`, `LINK_URL='url'`, `LINK_TYPE_CHOICES`, `TARGET_FIELDS`.
    - Class flag `link_required = True`.
    - Fields: `link_type`, `link_category`, `link_product`, `link_page`, `link_url`.
    - Methods:
      - `clean()`. If `link_required` is False and `link_type == ''`, it accepts no link.
      - `save()`, which clears the targets of other link types.
      - `get_link_target()`.
      - `get_link_url() -> str | None`, which returns `None` when `link_type == ''`.
      - `get_target_label() -> str`.
- `configurable_menu.models` still exports `validate_menu_url` and `URL_ERROR`. Migration 0009 imports `validate_menu_url` from there, so it must stay the same function object.

- [ ] **Step 1: Create `apps/dashboard/configurable_menu/links.py`**

```python
"""Link fields shared by menu items and banner slides: a category, product, flat page or URL."""
from urllib.parse import urlparse

from django.core.exceptions import ValidationError
from django.db import models
from django.utils.translation import gettext_lazy as _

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


class LinkTargetMixin(models.Model):
    """Where something links to. Exactly one target field is used, chosen by `link_type`.

    Set `link_required = False` (and override `link_type` with blank=True, default='') to allow no link.
    """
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
    link_required = True

    link_type = models.CharField(_('Links to'), max_length=16, choices=LINK_TYPE_CHOICES, default=LINK_CATEGORY)
    link_category = models.ForeignKey('catalogue.Category', null=True, blank=True, on_delete=models.SET_NULL,
                                      related_name='+', verbose_name=_('Category'))
    link_product = models.ForeignKey('catalogue.Product', null=True, blank=True, on_delete=models.SET_NULL,
                                     related_name='+', verbose_name=_('Product'))
    link_page = models.ForeignKey('flatpages.FlatPage', null=True, blank=True, on_delete=models.SET_NULL,
                                  related_name='+', verbose_name=_('Page'))
    link_url = models.CharField(_('URL'), max_length=500, blank=True, validators=[validate_menu_url])

    class Meta:
        abstract = True

    def clean(self):
        super().clean()
        if not self.link_type and not self.link_required:
            return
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
        """The URL customers should go to, or None when there is no link or the target is missing,
        hidden or unsafe."""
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

- [ ] **Step 2: Rewrite `apps/dashboard/configurable_menu/models.py` to use the mixin**

Replace the whole file with:

```python
from django.db import models, transaction
from django.db.models import Q
from django.urls import reverse
from django.utils.translation import gettext_lazy as _
from oscar.apps.catalogue.abstract_models import AbstractCategory

# validate_menu_url and URL_ERROR stay importable from here: migration 0009 refers to
# apps.dashboard.configurable_menu.models.validate_menu_url.
from apps.dashboard.configurable_menu.links import URL_ERROR, LinkTargetMixin, validate_menu_url  # noqa: F401


class PartnerConfigurableMenu(models.Model):
    title = models.CharField(max_length=250)
    is_primary = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['is_primary'], condition=Q(is_primary=True),
                                               name='configurable_menu_single_primary')]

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


class PartnerConfigurableMenuItem(LinkTargetMixin, AbstractCategory):
    MAX_DEPTH = 3

    # Legacy fields: no longer used; removal is a separate, confirmed follow-up.
    category = models.ManyToManyField(
        'catalogue.Category', related_name="partner_menu_items",
        blank=True, verbose_name=_("Categories"))
    patner_menu = models.ForeignKey('PartnerConfigurableMenu', related_name='menu', on_delete=models.CASCADE)
    included_categories = models.ManyToManyField(
        'catalogue.Category', related_name='menu_includes', blank=True,
        verbose_name=_("Included Categories"))

    open_in_new_tab = models.BooleanField(_('Open in new tab'), default=False)

    class Meta:
        abstract = False
        app_label = 'configurable_menu'
        ordering = ['path']
        verbose_name = _("Configurable MenuItem")
        verbose_name_plural = _("Configurable MenuItems")
```

Before saving, compare with the current file. The only removals must be:
- the validator and `URL_ERROR`, which moved to `links.py`;
- the link constants, fields and methods, which moved to the mixin.

If the current file has anything else this listing lacks, keep it.

- [ ] **Step 3: Check that no migration is needed**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py makemigrations configurable_menu --check --dry-run`
Expected: `No changes detected in app 'configurable_menu'`.

- [ ] **Step 4: Run the menu suite**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.configurable_menu --noinput`
Expected: all tests PASS, with no test changed.

- [ ] **Step 5: Commit**

```bash
git add apps/dashboard/configurable_menu/links.py apps/dashboard/configurable_menu/models.py
git commit -m "refactor(menus): extract LinkTargetMixin so banner slides can share link fields (#50)"
```

---

### Task 3: Banner models, legacy HTML converter and migrations

**Files:**
- Modify: `apps/dashboard/banners/models.py` (whole file)
- Create: `apps/dashboard/banners/legacy.py`
- Create: `apps/dashboard/banners/migrations/0005_slide_editor_fields.py`, `0006_slide_content_data.py`
- Delete: `apps/dashboard/banners/tests.py`
- Create: `apps/dashboard/banners/tests/__init__.py` (empty), `tests/utils.py`, `tests/test_models.py`, `tests/test_legacy.py`

**Interfaces:**
- Consumes: `LinkTargetMixin` and `validate_menu_url` from Task 2.
- Produces:
  - `banner_image_upload_to(instance, filename) -> str`.
  - `Banner`: `.version -> str`, `.touch() -> None`, `.get_absolute_url()`. The last one reverses `dashboard:dashboard_banners:banner-editor`, which Task 6 creates.
  - `BannerImage` (a slide):
    - Statuses: `STATUS_NO_IMAGE='no_image'`, `STATUS_HIDDEN='hidden'`, `STATUS_SCHEDULED='scheduled'`, `STATUS_ENDED='ended'`, `STATUS_LIVE='live'`.
    - Fields: `image`, `mobile_image`, `alt_text`, `heading`, `subheading`, `button_text`, the link fields, `color`, `text_color`, `position`, `is_visible`, `starts_at`, `ends_at`, `legacy_content`.
    - Methods: `.status(at) -> str` and `.is_live(at) -> bool`.
  - `legacy.convert_legacy_html(html: str) -> {'heading', 'subheading', 'button_text', 'link_url'}`.
  - Test helpers in `banners.tests.utils`:
    - `TenantTestCase`, `Banner`, `Slide`;
    - `image_file(name='acme-test.png', fmt='PNG', size=(4, 4))`;
    - `make_banner(title='ACME-TEST Banner')`, `make_slide(banner, image=True, **fields)`;
    - re-exported `make_category`, `make_product`, `make_page`, `make_user`.

- [ ] **Step 1: Replace `apps/dashboard/banners/tests.py` with a test package and write the test helpers**

```bash
git rm apps/dashboard/banners/tests.py
mkdir -p apps/dashboard/banners/tests && touch apps/dashboard/banners/tests/__init__.py
```

`apps/dashboard/banners/tests/utils.py`:

```python
"""Factories for banner tests. All data is obviously fake (ACME-TEST)."""
import shutil
import tempfile
from io import BytesIO

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from oscar.core.loading import get_model
from PIL import Image

from apps.dashboard.configurable_menu.tests.utils import TenantTestCase as BaseTenantTestCase
from apps.dashboard.configurable_menu.tests.utils import make_category, make_page, make_product, make_user  # noqa: F401

Banner = get_model('banners', 'Banner')
Slide = get_model('banners', 'BannerImage')

CONTENT_TYPES = {'PNG': 'image/png', 'JPEG': 'image/jpeg', 'WEBP': 'image/webp', 'GIF': 'image/gif'}


class TenantTestCase(BaseTenantTestCase):
    """Uses a temporary media folder and local storages, so tests never write to S3."""

    def setUp(self):
        super().setUp()
        media_root = tempfile.mkdtemp(prefix='acme-test-media-')
        self.addCleanup(shutil.rmtree, media_root, ignore_errors=True)
        storages = override_settings(MEDIA_ROOT=media_root, STORAGES={
            'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
            'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
        })
        storages.enable()
        self.addCleanup(storages.disable)


def image_file(name='acme-test.png', fmt='PNG', size=(4, 4)):
    buffer = BytesIO()
    Image.new('RGB', size, (200, 10, 10)).save(buffer, fmt)
    return SimpleUploadedFile(name, buffer.getvalue(), content_type=CONTENT_TYPES[fmt])


def make_banner(title='ACME-TEST Banner'):
    return Banner.objects.create(title=title)


def make_slide(banner, image=True, **fields):
    fields.setdefault('position', banner.images.count())
    slide = Slide(banner=banner, **fields)
    if image:
        slide.image = image_file()
    slide.save()
    return slide
```

- [ ] **Step 2: Write the failing model tests**

`apps/dashboard/banners/tests/test_models.py`:

```python
import datetime
import time

from django.core.exceptions import ValidationError
from django.db import connection

from apps.dashboard.banners.models import banner_image_upload_to
from apps.dashboard.banners.tests.utils import (Slide, TenantTestCase, make_banner, make_category, make_slide)

NOW = datetime.datetime(2030, 6, 1, 12, 0)


class BannerTests(TenantTestCase):
    def test_slug_is_kept_when_renamed(self):
        banner = make_banner('ACME-TEST Home')
        self.assertEqual(banner.slug, 'acme-test-home')
        banner.title = 'ACME-TEST Renamed'
        banner.save()
        banner.refresh_from_db()
        self.assertEqual(banner.slug, 'acme-test-home')

    def test_touch_changes_version(self):
        banner = make_banner()
        before = banner.version
        time.sleep(0.001)
        banner.touch()
        banner.refresh_from_db()
        self.assertNotEqual(banner.version, before)

    def test_slides_are_ordered_by_position(self):
        banner = make_banner()
        second = make_slide(banner, position=1)
        first = make_slide(banner, position=0)
        self.assertEqual(list(banner.images.all()), [first, second])


class UploadPathTests(TenantTestCase):
    def test_random_name_in_schema_folder_keeps_only_image_extensions(self):
        path = banner_image_upload_to(None, 'Summer Sale.JPG')
        folder, name = path.rsplit('/', 1)
        self.assertEqual(folder, 'banners/{}'.format(connection.schema_name))
        self.assertTrue(name.endswith('.jpg'))
        self.assertEqual(len(name), 32 + len('.jpg'))
        self.assertNotIn('Summer', path)
        self.assertTrue(banner_image_upload_to(None, 'x.svg').rsplit('/', 1)[1].isalnum())


class SlideCleanTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        self.banner = make_banner()

    def slide(self, **fields):
        return Slide(banner=self.banner, **fields)

    def test_no_button_needs_no_link(self):
        self.slide(heading='ACME-TEST').clean()

    def test_button_text_and_link_go_together(self):
        with self.assertRaises(ValidationError) as ctx:
            self.slide(button_text='Shop').clean()
        self.assertIn('link_type', ctx.exception.message_dict)
        with self.assertRaises(ValidationError) as ctx:
            self.slide(link_type='url', link_url='/acme-test/').clean()
        self.assertIn('button_text', ctx.exception.message_dict)
        self.slide(button_text='Shop', link_type='url', link_url='/acme-test/').clean()

    def test_link_target_is_required_for_its_type(self):
        with self.assertRaises(ValidationError) as ctx:
            self.slide(button_text='Shop', link_type='category').clean()
        self.assertIn('link_category', ctx.exception.message_dict)

    def test_end_must_be_after_start(self):
        for end in (NOW, NOW - datetime.timedelta(minutes=1)):
            with self.subTest(end=end), self.assertRaises(ValidationError) as ctx:
                self.slide(starts_at=NOW, ends_at=end).clean()
            self.assertIn('ends_at', ctx.exception.message_dict)
        self.slide(starts_at=NOW, ends_at=NOW + datetime.timedelta(minutes=1)).clean()

    def test_save_clears_targets_of_other_types(self):
        category = make_category()
        slide = make_slide(self.banner, button_text='Shop', link_type='category', link_category=category,
                           link_url='/stale/')
        self.assertEqual(slide.link_url, '')
        slide.link_type = ''
        slide.button_text = ''
        slide.save()
        self.assertIsNone(slide.link_category)
        self.assertIsNone(slide.get_link_url())


class SlideStatusTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        self.banner = make_banner()

    def test_status_order_and_boundaries(self):
        hour = datetime.timedelta(hours=1)
        cases = [
            (dict(image=False), Slide.STATUS_NO_IMAGE),
            (dict(image=False, is_visible=False), Slide.STATUS_NO_IMAGE),
            (dict(is_visible=False), Slide.STATUS_HIDDEN),
            (dict(starts_at=NOW + hour), Slide.STATUS_SCHEDULED),
            (dict(ends_at=NOW), Slide.STATUS_ENDED),
            (dict(starts_at=NOW, ends_at=NOW + hour), Slide.STATUS_LIVE),
            (dict(), Slide.STATUS_LIVE),
        ]
        for fields, expected in cases:
            with self.subTest(fields=fields):
                slide = make_slide(self.banner, **fields)
                self.assertEqual(slide.status(NOW), expected)
                self.assertEqual(slide.is_live(NOW), expected == Slide.STATUS_LIVE)
```

- [ ] **Step 3: Write the failing converter tests**

`apps/dashboard/banners/tests/test_legacy.py`:

```python
import importlib

from django.apps import apps as django_apps
from django.test import SimpleTestCase

from apps.dashboard.banners.legacy import convert_legacy_html
from apps.dashboard.banners.tests.utils import Slide, TenantTestCase, make_banner


class ConvertLegacyHtmlTests(SimpleTestCase):
    def test_heading_body_and_button(self):
        html = ('<h2 class="x">Summer <b>Sale</b></h2><p>Up to 50%&nbsp;off</p>'
                '<p>Ends soon</p><a class="btn" href="/acme-test/sale/">Shop now</a>')
        self.assertEqual(convert_legacy_html(html), {
            'heading': 'Summer Sale', 'subheading': 'Up to 50% off Ends soon',
            'button_text': 'Shop now', 'link_url': '/acme-test/sale/'})

    def test_unsafe_links_scripts_and_styles_are_dropped(self):
        html = '<script>alert(1)</script><style>p{}</style><a href="javascript:alert(1)">Click</a>'
        self.assertEqual(convert_legacy_html(html), {
            'heading': '', 'subheading': 'Click', 'button_text': '', 'link_url': ''})

    def test_link_without_text_is_not_a_button(self):
        result = convert_legacy_html('<a href="/acme-test/"><img src="/x.png"></a><p>Text</p>')
        self.assertEqual((result['button_text'], result['link_url'], result['subheading']), ('', '', 'Text'))

    def test_lengths_are_capped_and_empty_input_is_fine(self):
        result = convert_legacy_html('<h1>{}</h1><p>{}</p>'.format('H' * 300, 'B' * 300))
        self.assertEqual((len(result['heading']), len(result['subheading'])), (120, 255))
        self.assertEqual(convert_legacy_html(''), {'heading': '', 'subheading': '', 'button_text': '', 'link_url': ''})
        self.assertEqual(convert_legacy_html(None)['heading'], '')


class DataMigrationTests(TenantTestCase):
    def test_forwards_converts_slides_and_numbers_positions(self):
        migration = importlib.import_module('apps.dashboard.banners.migrations.0006_slide_content_data')
        banner = make_banner('ACME-TEST Home')
        first = Slide.objects.create(banner=banner, image='banners/x/a.png', position=9,
                                     legacy_content='<h1>Hello</h1><a href="https://example.test/">Go</a>')
        second = Slide.objects.create(banner=banner, image='banners/x/b.png', position=3, is_visible=False,
                                      legacy_content='<p>Plain</p>')

        migration.forwards(django_apps, None)

        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual((first.position, second.position), (0, 1))
        self.assertEqual((first.heading, first.button_text, first.link_type, first.link_url),
                         ('Hello', 'Go', 'url', 'https://example.test/'))
        self.assertEqual((second.subheading, second.link_type, second.button_text), ('Plain', '', ''))
        self.assertEqual(first.alt_text, 'ACME-TEST Home')
        self.assertTrue(second.is_visible)
        self.assertIn('<h1>Hello</h1>', first.legacy_content)
```

- [ ] **Step 4: Run the tests to confirm they fail**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.banners --noinput`
Expected: ERROR at import (`cannot import name 'banner_image_upload_to'`, `No module named 'apps.dashboard.banners.legacy'`).

- [ ] **Step 5: Rewrite `apps/dashboard/banners/models.py`**

```python
import os
import uuid

from colorfield.fields import ColorField
from django.core.exceptions import ValidationError
from django.db import connection, models
from django.urls import reverse
from django.utils.translation import gettext_lazy as _
from oscar.models.fields import AutoSlugField

from apps.dashboard.configurable_menu.links import LinkTargetMixin

IMAGE_EXTENSIONS = {'.jpg', '.jpeg', '.png', '.webp'}


def get_tenant_specific_upload_folder(instance, filename):
    """Old upload path. Kept only because migration 0001 refers to it."""
    return 'banners/{0}/{1}'.format(connection.tenant.name, filename)


def banner_image_upload_to(instance, filename):
    """banners/<schema>/<random>.<ext>: per-store folder, no collisions, no original file names."""
    extension = os.path.splitext(filename)[1].lower()
    if extension not in IMAGE_EXTENSIONS:
        extension = ''
    return 'banners/{}/{}{}'.format(connection.schema_name, uuid.uuid4().hex, extension)


class Banner(models.Model):
    title = models.CharField(verbose_name='Banner Title', max_length=255)
    # Set once from the title; themes look banners up by it, so it never changes.
    slug = AutoSlugField(_('Slug'), max_length=128, unique=True, populate_from='title')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.title

    def get_absolute_url(self):
        return reverse('dashboard:dashboard_banners:banner-editor', args=(self.pk,))

    @property
    def version(self):
        """Opaque token the editor sends back to detect concurrent changes."""
        return self.updated_at.isoformat()

    def touch(self):
        self.save(update_fields=['updated_at'])


class BannerImage(LinkTargetMixin, models.Model):
    """One slide of a banner."""
    STATUS_NO_IMAGE, STATUS_HIDDEN, STATUS_SCHEDULED, STATUS_ENDED, STATUS_LIVE = (
        'no_image', 'hidden', 'scheduled', 'ended', 'live')
    link_required = False

    banner = models.ForeignKey(Banner, on_delete=models.CASCADE, related_name='images')
    image = models.ImageField(_('Desktop image'), upload_to=banner_image_upload_to, blank=True)
    mobile_image = models.ImageField(_('Mobile image'), upload_to=banner_image_upload_to, blank=True)
    alt_text = models.CharField(_('Alt text'), max_length=255, blank=True)
    heading = models.CharField(_('Heading'), max_length=120, blank=True)
    subheading = models.CharField(_('Subheading'), max_length=255, blank=True)
    button_text = models.CharField(_('Button text'), max_length=40, blank=True)
    link_type = models.CharField(_('Links to'), max_length=16, choices=LinkTargetMixin.LINK_TYPE_CHOICES,
                                 blank=True, default='')
    color = ColorField(format='hex')
    text_color = ColorField(_('Text colour'), default='#222222')
    position = models.PositiveIntegerField(_('Position'), default=0)
    is_visible = models.BooleanField(_('Visible'), default=True)
    starts_at = models.DateTimeField(_('Show from'), null=True, blank=True)
    ends_at = models.DateTimeField(_('Show until'), null=True, blank=True)
    # The free-form HTML from before the editor. Read-only, never rendered.
    legacy_content = models.TextField(_('Original content'), blank=True)

    class Meta:
        ordering = ['position', 'id']

    def __str__(self):
        return self.heading or self.banner.title

    def clean(self):
        super().clean()
        errors = {}
        if self.button_text and not self.link_type:
            errors['link_type'] = [_('Choose where the button links to.')]
        if self.link_type and not self.button_text:
            errors['button_text'] = [_('Enter the button text, or choose "No button".')]
        if self.starts_at and self.ends_at and self.ends_at <= self.starts_at:
            errors['ends_at'] = [_('The end must be after the start.')]
        if errors:
            raise ValidationError(errors)

    def status(self, at):
        if not self.image:
            return self.STATUS_NO_IMAGE
        if not self.is_visible:
            return self.STATUS_HIDDEN
        if self.starts_at and at < self.starts_at:
            return self.STATUS_SCHEDULED
        if self.ends_at and at >= self.ends_at:
            return self.STATUS_ENDED
        return self.STATUS_LIVE

    def is_live(self, at):
        return self.status(at) == self.STATUS_LIVE
```

- [ ] **Step 6: Create `apps/dashboard/banners/legacy.py`**

```python
"""Turns the old free-form slide HTML into the structured slide fields. Used by migration 0006.

First h1-h4 -> heading; first link with a safe URL and some text -> button; other visible text -> subheading.
Script and style contents are dropped. Nothing here is ever rendered as HTML.
"""
import re
from html.parser import HTMLParser

from django.core.exceptions import ValidationError

from apps.dashboard.configurable_menu.links import validate_menu_url

HEADING_TAGS = {'h1', 'h2', 'h3', 'h4'}
SKIP_TAGS = {'script', 'style'}
BLOCK_TAGS = {'p', 'div', 'br', 'li', 'ul', 'ol', 'section', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6'}
LIMITS = {'heading': 120, 'subheading': 255, 'button_text': 40}


def _text(parts, limit):
    return re.sub(r'\s+', ' ', ''.join(parts)).strip()[:limit].rstrip()


class _SlideParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.heading, self.body, self.button = [], [], []
        self.link_url = ''
        self.in_heading = self.heading_done = self.in_button = False
        self.skip = 0

    def _target(self):
        if self.in_button:
            return self.button
        return self.heading if self.in_heading else self.body

    def handle_starttag(self, tag, attrs):
        if tag in SKIP_TAGS:
            self.skip += 1
            return
        if tag in BLOCK_TAGS:
            self._target().append(' ')
        if tag in HEADING_TAGS and not self.heading_done:
            self.in_heading = True
        elif tag == 'a' and not self.link_url:
            href = (dict(attrs).get('href') or '').strip()
            try:
                validate_menu_url(href)
            except ValidationError:
                return
            self.link_url = href
            self.in_button = True

    def handle_endtag(self, tag):
        if tag in SKIP_TAGS:
            self.skip = max(0, self.skip - 1)
            return
        if tag in HEADING_TAGS and self.in_heading:
            self.in_heading, self.heading_done = False, True
        elif tag == 'a' and self.in_button:
            self.in_button = False
        if tag in BLOCK_TAGS:
            self._target().append(' ')

    def handle_data(self, data):
        if not self.skip:
            self._target().append(data)


def convert_legacy_html(html):
    parser = _SlideParser()
    parser.feed(html or '')
    parser.close()
    button_text = _text(parser.button, LIMITS['button_text'])
    link_url = parser.link_url if button_text else ''
    return {
        'heading': _text(parser.heading, LIMITS['heading']),
        'subheading': _text(parser.body, LIMITS['subheading']),
        'button_text': button_text if link_url else '',
        'link_url': link_url,
    }
```

- [ ] **Step 7: Write the schema migration `apps/dashboard/banners/migrations/0005_slide_editor_fields.py`**

```python
import colorfield.fields
import django.db.models.deletion
from django.db import migrations, models

import apps.dashboard.banners.models
import apps.dashboard.configurable_menu.links


class Migration(migrations.Migration):

    dependencies = [
        ('banners', '0004_alter_bannerimage_color'),
        ('catalogue', '0029_product_code'),
        ('flatpages', '0001_initial'),
    ]

    operations = [
        # Existing rows get the migration time (the schema editor fills auto_now fields).
        migrations.AddField(model_name='banner', name='created_at',
                            field=models.DateTimeField(auto_now_add=True)),
        migrations.AddField(model_name='banner', name='updated_at', field=models.DateTimeField(auto_now=True)),
        migrations.RenameField(model_name='bannerimage', old_name='content', new_name='legacy_content'),
        migrations.AlterField(model_name='bannerimage', name='legacy_content',
                              field=models.TextField(blank=True, verbose_name='Original content')),
        migrations.AlterField(model_name='bannerimage', name='image', field=models.ImageField(
            blank=True, upload_to=apps.dashboard.banners.models.banner_image_upload_to, verbose_name='Desktop image')),
        migrations.AddField(model_name='bannerimage', name='mobile_image', field=models.ImageField(
            blank=True, upload_to=apps.dashboard.banners.models.banner_image_upload_to, verbose_name='Mobile image')),
        migrations.AddField(model_name='bannerimage', name='alt_text',
                            field=models.CharField(blank=True, max_length=255, verbose_name='Alt text')),
        migrations.AddField(model_name='bannerimage', name='heading',
                            field=models.CharField(blank=True, max_length=120, verbose_name='Heading')),
        migrations.AddField(model_name='bannerimage', name='subheading',
                            field=models.CharField(blank=True, max_length=255, verbose_name='Subheading')),
        migrations.AddField(model_name='bannerimage', name='button_text',
                            field=models.CharField(blank=True, max_length=40, verbose_name='Button text')),
        migrations.AddField(model_name='bannerimage', name='link_type', field=models.CharField(
            blank=True, choices=[('category', 'Category'), ('product', 'Product'), ('page', 'Page'), ('url', 'URL')],
            default='', max_length=16, verbose_name='Links to')),
        migrations.AddField(model_name='bannerimage', name='link_category', field=models.ForeignKey(
            blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+',
            to='catalogue.category', verbose_name='Category')),
        migrations.AddField(model_name='bannerimage', name='link_product', field=models.ForeignKey(
            blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+',
            to='catalogue.product', verbose_name='Product')),
        migrations.AddField(model_name='bannerimage', name='link_page', field=models.ForeignKey(
            blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+',
            to='flatpages.flatpage', verbose_name='Page')),
        migrations.AddField(model_name='bannerimage', name='link_url', field=models.CharField(
            blank=True, max_length=500, validators=[apps.dashboard.configurable_menu.links.validate_menu_url],
            verbose_name='URL')),
        migrations.AddField(model_name='bannerimage', name='text_color', field=colorfield.fields.ColorField(
            default='#222222', image_field=None, max_length=25, samples=None, verbose_name='Text colour')),
        migrations.AddField(model_name='bannerimage', name='position',
                            field=models.PositiveIntegerField(default=0, verbose_name='Position')),
        migrations.AddField(model_name='bannerimage', name='is_visible',
                            field=models.BooleanField(default=True, verbose_name='Visible')),
        migrations.AddField(model_name='bannerimage', name='starts_at',
                            field=models.DateTimeField(blank=True, null=True, verbose_name='Show from')),
        migrations.AddField(model_name='bannerimage', name='ends_at',
                            field=models.DateTimeField(blank=True, null=True, verbose_name='Show until')),
        migrations.AlterModelOptions(name='bannerimage', options={'ordering': ['position', 'id']}),
    ]
```

- [ ] **Step 8: Write the data migration `apps/dashboard/banners/migrations/0006_slide_content_data.py`**

```python
from django.db import migrations

from apps.dashboard.banners.legacy import convert_legacy_html

FIELDS = ['position', 'heading', 'subheading', 'button_text', 'link_type', 'link_url', 'alt_text', 'is_visible']


def forwards(apps, schema_editor):
    """Number slides in creation order and fill the structured fields from the old HTML.
    The HTML itself stays in legacy_content, so the reverse step has nothing to undo."""
    Banner = apps.get_model('banners', 'Banner')
    Slide = apps.get_model('banners', 'BannerImage')
    for banner in Banner.objects.all():
        for position, slide in enumerate(Slide.objects.filter(banner=banner).order_by('pk')):
            converted = convert_legacy_html(slide.legacy_content)
            slide.position = position
            slide.heading = converted['heading']
            slide.subheading = converted['subheading']
            slide.button_text = converted['button_text']
            slide.link_type = 'url' if converted['link_url'] else ''
            slide.link_url = converted['link_url']
            slide.alt_text = banner.title[:255]
            slide.is_visible = True
            slide.save(update_fields=FIELDS)


class Migration(migrations.Migration):

    dependencies = [
        ('banners', '0005_slide_editor_fields'),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
```

- [ ] **Step 9: Check that the hand-written migration matches the models**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py makemigrations banners --check --dry-run`
Expected: `No changes detected in app 'banners'`. If a change is reported, fix the field arguments in 0005, not the model, so the two match. Then run the check again.

- [ ] **Step 10: Run the tests**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.banners --noinput`
Expected: all tests in `test_models` and `test_legacy` PASS.

- [ ] **Step 11: Apply the migrations to the dev database and check them**

Run:

```bash
docker exec -w /src/backend com.oscar.store python3 manage.py migrate_schemas --noinput
docker exec -w /src/backend com.oscar.store python3 manage.py migrate_schemas banners 0004 --noinput
docker exec -w /src/backend com.oscar.store python3 manage.py migrate_schemas --noinput
```

Expected: all three commands succeed. The second one rolls back through 0006 (no-op) and 0005, and the third one goes forward again. This checks that the migrations reverse cleanly. The rollback only touches the new columns in local dev data; no production data is involved.

- [ ] **Step 12: Commit**

```bash
git add apps/dashboard/banners/models.py apps/dashboard/banners/legacy.py apps/dashboard/banners/migrations apps/dashboard/banners/tests
git commit -m "feat(banners): structured, schedulable slides with shared link fields and legacy HTML conversion (#50)"
```

---

### Task 4: Banner service layer and forms

**Files:**
- Modify: `apps/dashboard/banners/forms.py` (whole file)
- Create: `apps/dashboard/banners/services.py`
- Create: `apps/dashboard/banners/tests/test_services.py`

**Interfaces:**
- Consumes:
  - `InvalidData`, `ActionError`, `ConflictError` and `form_errors` from `apps.dashboard.ajax` (Task 1).
  - From Task 3: the models, and `Slide.status(at)` / `Slide.is_live(at)`.
- Produces (in `apps.dashboard.banners.services`):
  - Constants: `PLACEMENTS: dict[str, str]`, `MAX_IMAGE_BYTES = 5 * 1024 * 1024`, `IMAGE_KINDS = {'desktop': 'image', 'mobile': 'mobile_image'}`.
  - `StaleBannerError(ConflictError)`.
  - Reads:
    - `serialize_banner(banner, at) -> {'version', 'slides': [slide dict]}`. Each slide dict has these keys: `id, heading, subheading, button_text, alt_text, link_type, target_id, target_label, link_url, url, broken, color, text_color, visible, starts_at, ends_at, status, image_url, mobile_image_url, legacy_content`.
    - `live_slides(banner, at) -> list[dict]`. Keys: `heading, subheading, button_text, url, image_url, mobile_image_url, alt, color, text_color`.
    - `banner_summaries(at) -> list[{'banner', 'slide_count', 'live_count', 'thumbnail_url', 'placement'}]`.
  - Banner writes:
    - `create_banner(data, user) -> Banner`
    - `rename_banner(banner_id, data, user) -> Banner`
    - `delete_banner(banner_id, user) -> int` (the number of slides deleted)
  - Slide writes:
    - `create_slide(banner_id, version, user) -> Slide`
    - `update_slide(banner_id, slide_id, version, data, user) -> Slide`
    - `reorder_slides(banner_id, version, order, user) -> None`
    - `delete_slide(banner_id, slide_id, version, user) -> None`
    - `set_slide_image(banner_id, slide_id, version, kind, image, user) -> Slide`
- `forms.BannerForm` (`title`) and `forms.SlideDataForm`.

- [ ] **Step 1: Write the failing tests**

`apps/dashboard/banners/tests/test_services.py`:

```python
import datetime
import time

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection

from apps.dashboard.banners import services
from apps.dashboard.banners.tests.utils import (Banner, Slide, TenantTestCase, image_file, make_banner, make_category,
                                                make_slide, make_user)

NOW = datetime.datetime(2030, 6, 1, 12, 0)


def slide_data(**overrides):
    data = {'heading': 'ACME-TEST Heading', 'subheading': 'ACME-TEST Sub', 'button_text': 'Shop',
            'alt_text': 'ACME-TEST alt', 'link_type': 'url', 'link_category': None, 'link_product': None,
            'link_page': None, 'link_url': '/acme-test/', 'color': '#FFFFFF', 'text_color': '#222222',
            'is_visible': True, 'starts_at': None, 'ends_at': None}
    data.update(overrides)
    return data


class ServiceTestCase(TenantTestCase):
    def setUp(self):
        super().setUp()
        self.user = make_user('acme-test-staff', staff=True)
        self.banner = make_banner()

    def version(self):
        self.banner.refresh_from_db()
        return self.banner.version


class BannerServiceTests(ServiceTestCase):
    def test_create_rename_delete(self):
        banner = services.create_banner({'title': 'ACME-TEST New'}, self.user)
        self.assertEqual(banner.slug, 'acme-test-new')
        services.rename_banner(banner.pk, {'title': 'ACME-TEST Renamed'}, self.user)
        banner.refresh_from_db()
        self.assertEqual((banner.title, banner.slug), ('ACME-TEST Renamed', 'acme-test-new'))
        make_slide(banner)
        make_slide(banner)
        self.assertEqual(services.delete_banner(banner.pk, self.user), 2)
        self.assertFalse(Banner.objects.filter(pk=banner.pk).exists())

    def test_title_is_required(self):
        with self.assertRaises(services.InvalidData) as ctx:
            services.create_banner({'title': ''}, self.user)
        self.assertIn('title', ctx.exception.errors)

    def test_audit_lines_hold_ids_only(self):
        with self.assertLogs('primzel.audit', 'INFO') as logs:
            services.rename_banner(self.banner.pk, {'title': 'ACME-TEST Secret Title'}, self.user)
        line = logs.output[0]
        self.assertIn('action=banner_renamed banner_id={} slide_id=- user_id={} schema={}'.format(
            self.banner.pk, self.user.pk, connection.schema_name), line)
        self.assertNotIn('Secret', line)


class SlideServiceTests(ServiceTestCase):
    def test_create_slide_is_hidden_and_last_and_bumps_version(self):
        make_slide(self.banner)
        before = self.version()
        time.sleep(0.001)
        slide = services.create_slide(self.banner.pk, before, self.user)
        self.assertEqual((slide.position, slide.is_visible), (1, False))
        self.assertNotEqual(self.version(), before)

    def test_stale_or_missing_version_is_rejected(self):
        for version in (None, '2000-01-01T00:00:00'):
            with self.subTest(version=version), self.assertRaises(services.StaleBannerError):
                services.create_slide(self.banner.pk, version, self.user)

    def test_update_slide_and_validation(self):
        slide = make_slide(self.banner)
        services.update_slide(self.banner.pk, slide.pk, self.version(), slide_data(), self.user)
        slide.refresh_from_db()
        self.assertEqual((slide.heading, slide.link_url), ('ACME-TEST Heading', '/acme-test/'))
        for bad, field in ((slide_data(link_url='javascript:alert(1)'), 'link_url'),
                           (slide_data(button_text=''), 'button_text'),
                           (slide_data(starts_at='2030-01-02T10:00', ends_at='2030-01-01T10:00'), 'ends_at'),
                           (slide_data(color='red;background:url(x)'), 'color')):
            with self.subTest(field=field), self.assertRaises(services.InvalidData) as ctx:
                services.update_slide(self.banner.pk, slide.pk, self.version(), bad, self.user)
            self.assertIn(field, ctx.exception.errors)

    def test_slides_of_another_banner_are_not_found(self):
        other = make_slide(make_banner('ACME-TEST Other'))
        with self.assertRaises(Slide.DoesNotExist):
            services.update_slide(self.banner.pk, other.pk, self.version(), slide_data(), self.user)
        with self.assertRaises(Slide.DoesNotExist):
            services.delete_slide(self.banner.pk, other.pk, self.version(), self.user)

    def test_reorder_needs_exactly_this_banners_slides(self):
        a, b, c = make_slide(self.banner), make_slide(self.banner), make_slide(self.banner)
        foreign = make_slide(make_banner('ACME-TEST Other'))
        services.reorder_slides(self.banner.pk, self.version(), [c.pk, a.pk, b.pk], self.user)
        self.assertEqual(list(self.banner.images.values_list('pk', flat=True)), [c.pk, a.pk, b.pk])
        for order in ([a.pk, b.pk], [a.pk, b.pk, c.pk, foreign.pk], [a.pk, a.pk, b.pk], [a.pk, b.pk, foreign.pk],
                      'nope', [a.pk, b.pk, True]):
            with self.subTest(order=order), self.assertRaises(services.ActionError):
                services.reorder_slides(self.banner.pk, self.version(), order, self.user)

    def test_delete_slide(self):
        slide = make_slide(self.banner)
        services.delete_slide(self.banner.pk, slide.pk, self.version(), self.user)
        self.assertFalse(Slide.objects.filter(pk=slide.pk).exists())


class SlideImageTests(ServiceTestCase):
    def setUp(self):
        super().setUp()
        self.slide = make_slide(self.banner, image=False)

    def upload(self, kind, image):
        return services.set_slide_image(self.banner.pk, self.slide.pk, self.version(), kind, image, self.user)

    def test_upload_each_format_then_remove(self):
        for fmt, ext in (('PNG', '.png'), ('JPEG', '.jpg'), ('WEBP', '.webp')):
            with self.subTest(fmt=fmt):
                slide = self.upload('desktop', image_file('ACME-TEST photo' + ext, fmt))
                self.assertTrue(slide.image.name.startswith('banners/{}/'.format(connection.schema_name)))
                self.assertTrue(slide.image.name.endswith(ext))
                self.assertNotIn('photo', slide.image.name)
        self.upload('mobile', image_file())
        slide = self.upload('desktop', None)
        self.assertFalse(slide.image)
        self.assertTrue(slide.mobile_image)

    def test_rejects_bad_files_and_kinds(self):
        bad = [
            ('desktop', SimpleUploadedFile('x.png', b'not an image', content_type='image/png'), 'image'),
            ('desktop', SimpleUploadedFile('x.svg', b'<svg xmlns="http://www.w3.org/2000/svg"/>',
                                           content_type='image/svg+xml'), 'image'),
            ('desktop', image_file('x.gif', 'GIF'), 'image'),
            ('banner', image_file(), 'kind'),
        ]
        for kind, upload, field in bad:
            with self.subTest(name=upload.name, kind=kind), self.assertRaises(services.InvalidData) as ctx:
                self.upload(kind, upload)
            self.assertIn(field, ctx.exception.errors)

    def test_rejects_files_over_5_mb(self):
        upload = image_file()
        upload.size = services.MAX_IMAGE_BYTES + 1
        with self.assertRaises(services.InvalidData):
            self.upload('desktop', upload)


class ReadTests(ServiceTestCase):
    def test_serialize_banner(self):
        category = make_category()
        slide = make_slide(self.banner, heading='ACME-TEST', button_text='Shop', link_type='category',
                           link_category=category, starts_at=NOW + datetime.timedelta(days=1))
        data = services.serialize_banner(self.banner, NOW)
        self.assertEqual(data['version'], self.banner.version)
        node = data['slides'][0]
        self.assertEqual((node['id'], node['status'], node['target_id'], node['broken']),
                         (slide.pk, 'scheduled', category.pk, False))
        self.assertEqual(node['starts_at'], '2030-06-02T12:00:00')
        category.delete()
        self.assertTrue(services.serialize_banner(self.banner, NOW)['slides'][0]['broken'])

    def test_live_slides_filters_orders_and_sanitises(self):
        hour = datetime.timedelta(hours=1)
        second = make_slide(self.banner, position=2, heading='ACME-TEST Second')
        make_slide(self.banner, position=1, is_visible=False)
        make_slide(self.banner, position=0, image=False)
        make_slide(self.banner, position=3, ends_at=NOW)
        first = make_slide(self.banner, position=1, heading='ACME-TEST First', starts_at=NOW - hour,
                           button_text='Shop', link_type='url', link_url='/acme-test/')
        Slide.objects.filter(pk=second.pk).update(color='red;x', text_color='')
        slides = services.live_slides(self.banner, NOW)
        self.assertEqual([s['heading'] for s in slides], ['ACME-TEST First', 'ACME-TEST Second'])
        self.assertEqual(slides[0]['url'], '/acme-test/')
        self.assertIsNone(slides[1]['url'])
        self.assertEqual((slides[1]['color'], slides[1]['text_color']), ('#FFFFFF', '#222222'))
        self.assertEqual(slides[1]['alt'], 'ACME-TEST Second')
        self.assertEqual(first.pk, Slide.objects.get(heading='ACME-TEST First').pk)

    def test_banner_summaries(self):
        make_slide(self.banner)
        make_slide(self.banner, is_visible=False)
        home = make_banner('Main Banner')
        summaries = {s['banner'].pk: s for s in services.banner_summaries(NOW)}
        mine = summaries[self.banner.pk]
        self.assertEqual((mine['slide_count'], mine['live_count'], mine['placement']), (2, 1, None))
        self.assertTrue(mine['thumbnail_url'])
        self.assertEqual(str(summaries[home.pk]['placement']), 'Home page')
        self.assertIsNone(summaries[home.pk]['thumbnail_url'])
```

- [ ] **Step 2: Run the tests to confirm they fail**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.banners.tests.test_services --noinput`
Expected: ERROR, `ImportError: cannot import name 'services'`.

- [ ] **Step 3: Rewrite `apps/dashboard/banners/forms.py`**

```python
"""Validation for banner JSON payloads. ModelForm runs the model's clean() as well."""
from django import forms
from oscar.core.loading import get_model

Banner = get_model('banners', 'Banner')
BannerImage = get_model('banners', 'BannerImage')


class BannerForm(forms.ModelForm):
    class Meta:
        model = Banner
        fields = ['title']


class SlideDataForm(forms.ModelForm):
    """Every editable slide field except the images, which have their own endpoint, and the banner,
    which comes from the URL and can never be changed."""

    class Meta:
        model = BannerImage
        fields = ['heading', 'subheading', 'button_text', 'alt_text', 'link_type', 'link_category', 'link_product',
                  'link_page', 'link_url', 'color', 'text_color', 'is_visible', 'starts_at', 'ends_at']
```

- [ ] **Step 4: Create `apps/dashboard/banners/services.py`**

```python
"""Reads and writes for banners and their slides. Views stay thin; every rule lives here.

Slide lookups are always scoped to the banner given by the caller. Slide mutations lock the banner row,
check the editor's version (409 on mismatch) and bump it.
"""
import logging
import re

from django import forms
from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.db.models import Max
from django.utils.translation import gettext as _, gettext_lazy
from oscar.core.loading import get_model

from apps.dashboard.ajax import ActionError, ConflictError, InvalidData, form_errors  # noqa: F401 (re-exported)
from apps.dashboard.banners.forms import BannerForm, SlideDataForm

Banner = get_model('banners', 'Banner')
Slide = get_model('banners', 'BannerImage')

audit_logger = logging.getLogger('primzel.audit')

MAX_IMAGE_BYTES = 5 * 1024 * 1024
IMAGE_FORMATS = {'JPEG', 'PNG', 'WEBP'}
IMAGE_KINDS = {'desktop': 'image', 'mobile': 'mobile_image'}
# Where themes show a banner, by slug. Shown as a badge in the dashboard.
PLACEMENTS = {'main-banner': gettext_lazy('Home page')}
HEX_COLOR = re.compile(r'^#(?:[0-9A-Fa-f]{3}|[0-9A-Fa-f]{6}|[0-9A-Fa-f]{8})$')
DEFAULT_COLOR, DEFAULT_TEXT_COLOR = '#FFFFFF', '#222222'


class StaleBannerError(ConflictError):
    message = gettext_lazy('This banner was changed by someone else; it has been reloaded.')


def audit(action, user, banner_id, slide_id=None):
    # Ids only: no text, file names or URLs in logs.
    audit_logger.info('banner_audit action=%s banner_id=%s slide_id=%s user_id=%s schema=%s', action, banner_id,
                      slide_id if slide_id is not None else '-', getattr(user, 'pk', None), connection.schema_name)


def _lock_banner(banner_id, version):
    banner = Banner.objects.select_for_update().get(pk=banner_id)
    if version is None or version != banner.version:
        raise StaleBannerError()
    return banner


def _get_slide(banner, slide_id):
    return Slide.objects.get(pk=slide_id, banner=banner)


def _slides(banner):
    return (Slide.objects.filter(banner=banner).order_by('position', 'pk')
            .select_related('link_category', 'link_product', 'link_page'))


def _iso(value):
    return value.isoformat() if value else None


def safe_color(value, default):
    """Colours go into a style attribute: only plain hex values get through."""
    return value if value and HEX_COLOR.match(value) else default


# ---------- reads ----------

def serialize_slide(slide, at):
    url = slide.get_link_url()
    target = slide.get_link_target()
    return {
        'id': slide.pk,
        'heading': slide.heading,
        'subheading': slide.subheading,
        'button_text': slide.button_text,
        'alt_text': slide.alt_text,
        'link_type': slide.link_type,
        'target_id': target.pk if target is not None and slide.link_type != Slide.LINK_URL else None,
        'target_label': slide.get_target_label(),
        'link_url': slide.link_url,
        'url': url,
        'broken': bool(slide.link_type) and url is None,
        'color': slide.color,
        'text_color': slide.text_color,
        'visible': slide.is_visible,
        'starts_at': _iso(slide.starts_at),
        'ends_at': _iso(slide.ends_at),
        'status': slide.status(at),
        'image_url': slide.image.url if slide.image else None,
        'mobile_image_url': slide.mobile_image.url if slide.mobile_image else None,
        'legacy_content': slide.legacy_content,
    }


def serialize_banner(banner, at):
    return {'version': banner.version, 'slides': [serialize_slide(slide, at) for slide in _slides(banner)]}


def live_slides(banner, at):
    """What customers see at `at`: live slides in order, ready for banners/banner.html."""
    result = []
    for slide in _slides(banner):
        if not slide.is_live(at):
            continue
        result.append({
            'heading': slide.heading,
            'subheading': slide.subheading,
            'button_text': slide.button_text,
            'url': slide.get_link_url() if slide.button_text else None,
            'image_url': slide.image.url,
            'mobile_image_url': slide.mobile_image.url if slide.mobile_image else None,
            'alt': slide.alt_text or slide.heading,
            'color': safe_color(slide.color, DEFAULT_COLOR),
            'text_color': safe_color(slide.text_color, DEFAULT_TEXT_COLOR),
        })
    return result


def banner_summaries(at):
    summaries = []
    for banner in Banner.objects.prefetch_related('images').order_by('title', 'pk'):
        slides = list(banner.images.all())
        live = [slide for slide in slides if slide.is_live(at)]
        thumbnail = next((slide for slide in live + slides if slide.image), None)
        summaries.append({
            'banner': banner,
            'slide_count': len(slides),
            'live_count': len(live),
            'thumbnail_url': thumbnail.image.url if thumbnail else None,
            'placement': PLACEMENTS.get(banner.slug),
        })
    return summaries


# ---------- banners ----------

def create_banner(data, user):
    form = BannerForm({'title': data.get('title') or ''})
    if not form.is_valid():
        raise InvalidData(form_errors(form))
    banner = form.save()
    audit('banner_created', user, banner.pk)
    return banner


def rename_banner(banner_id, data, user):
    with transaction.atomic():
        banner = Banner.objects.select_for_update().get(pk=banner_id)
        form = BannerForm({'title': data.get('title') or ''}, instance=banner)
        if not form.is_valid():
            raise InvalidData(form_errors(form))
        form.save()
    audit('banner_renamed', user, banner_id)
    return banner


def delete_banner(banner_id, user):
    with transaction.atomic():
        banner = Banner.objects.select_for_update().get(pk=banner_id)
        count = Slide.objects.filter(banner=banner).count()
        banner.delete()
    audit('banner_deleted', user, banner_id)
    return count


# ---------- slides ----------

def create_slide(banner_id, version, user):
    """A new, empty slide at the end. Hidden until staff fill it in and switch it on."""
    with transaction.atomic():
        banner = _lock_banner(banner_id, version)
        last = Slide.objects.filter(banner=banner).aggregate(last=Max('position'))['last']
        slide = Slide.objects.create(banner=banner, position=0 if last is None else last + 1, is_visible=False)
        banner.touch()
    audit('slide_created', user, banner_id, slide.pk)
    return slide


def update_slide(banner_id, slide_id, version, data, user):
    with transaction.atomic():
        banner = _lock_banner(banner_id, version)
        slide = _get_slide(banner, slide_id)
        form = SlideDataForm(data, instance=slide)
        if not form.is_valid():
            raise InvalidData(form_errors(form))
        slide = form.save()
        banner.touch()
    audit('slide_updated', user, banner_id, slide_id)
    return slide


def reorder_slides(banner_id, version, order, user):
    if not isinstance(order, list) or not all(type(slide_id) is int for slide_id in order):
        raise ActionError(_('Invalid slide order.'))
    with transaction.atomic():
        banner = _lock_banner(banner_id, version)
        current = set(Slide.objects.filter(banner=banner).values_list('pk', flat=True))
        if len(order) != len(set(order)) or set(order) != current:
            raise ActionError(_('The order must list every slide of this banner exactly once.'))
        for position, slide_id in enumerate(order):
            Slide.objects.filter(pk=slide_id, banner=banner).update(position=position)
        banner.touch()
    audit('slides_reordered', user, banner_id)


def delete_slide(banner_id, slide_id, version, user):
    with transaction.atomic():
        banner = _lock_banner(banner_id, version)
        _get_slide(banner, slide_id).delete()
        banner.touch()
    audit('slide_deleted', user, banner_id, slide_id)


def _check_image(image):
    if image.size > MAX_IMAGE_BYTES:
        raise InvalidData({'image': [_('Images must be 5 MB or smaller.')]})
    try:
        checked = forms.ImageField().clean(image)  # Pillow check; rewinds the file afterwards
    except ValidationError as error:
        raise InvalidData({'image': error.messages})
    if getattr(getattr(checked, 'image', None), 'format', None) not in IMAGE_FORMATS:
        raise InvalidData({'image': [_('Use a JPEG, PNG or WebP image.')]})


def set_slide_image(banner_id, slide_id, version, kind, image, user):
    """Replace the desktop or mobile image with an upload, or remove it when `image` is None.
    Old files stay in storage (retention); only the reference changes."""
    field = IMAGE_KINDS.get(kind)
    if field is None:
        raise InvalidData({'kind': [_('Unknown image kind.')]})
    with transaction.atomic():
        banner = _lock_banner(banner_id, version)
        slide = _get_slide(banner, slide_id)
        if image is not None:
            _check_image(image)
            setattr(slide, field, image)
            action = 'slide_image_uploaded'
        else:
            setattr(slide, field, None)
            action = 'slide_image_removed'
        slide.save(update_fields=[field])
        banner.touch()
    audit(action, user, banner_id, slide_id)
    return slide
```

- [ ] **Step 5: Run the tests**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.banners --noinput`
Expected: all tests PASS.

Two places may need a fix:
- `test_update_slide_and_validation` with `color`: if colorfield's form field doesn't reject `red;background:url(x)`, add `validators=[colorfield.validators.color_hex_validator]`. Do this in `SlideDataForm.Meta`, or with a `clean_color` and a `clean_text_color` that use `services.HEX_COLOR`, rather than weakening the test.
- WebP: it is enabled in the container (`PIL.features.check('webp')` is `True`).

- [ ] **Step 6: Commit**

```bash
git add apps/dashboard/banners/forms.py apps/dashboard/banners/services.py apps/dashboard/banners/tests/test_services.py
git commit -m "feat(banners): service layer with version checks, image validation and audit logging (#50)"
```

---

### Task 5: Storefront banner: live slides only, escaped markup

**Files:**
- Modify: `apps/dashboard/banners/templatetags/banner_tags.py` (whole file)
- Modify: `apps/dashboard/banners/templates/banners/banner.html` (whole file)
- Create: `apps/dashboard/banners/tests/test_banner_tags.py`

**Interfaces:**
- Consumes: `services.live_slides(banner, at)` (Task 4).
- Produces:
  - `{% render_banner slug %}`, unchanged signature. It renders `banners/banner.html` with context `{'banner', 'slides'}`, or `''` when the banner is missing or no slide is live.
  - `banners/banner.html` expects `slides` (a list of `live_slides` dicts). Task 6's preview includes it too.

- [ ] **Step 1: Write the failing tests**

`apps/dashboard/banners/tests/test_banner_tags.py`:

```python
import datetime

from django.template import Context, Template
from django.utils import timezone

from apps.dashboard.banners.tests.utils import TenantTestCase, image_file, make_banner, make_slide


def render(slug='acme-test-banner'):
    return Template('{% load banner_tags %}{% render_banner "' + slug + '" %}').render(Context({}))


class RenderBannerTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        self.banner = make_banner('ACME-TEST Banner')

    def test_missing_banner_or_no_live_slides_renders_nothing(self):
        self.assertEqual(render('acme-test-missing').strip(), '')
        make_slide(self.banner, is_visible=False)
        self.assertEqual(render().strip(), '')

    def test_renders_live_slides_in_order_with_escaped_text(self):
        hour = datetime.timedelta(hours=1)
        make_slide(self.banner, position=1, heading='ACME-TEST Second', subheading='<script>alert(1)</script>')
        make_slide(self.banner, position=0, heading='ACME-TEST First', button_text='Shop now',
                   link_type='url', link_url='/acme-test/sale/', color='#112233', text_color='#445566')
        make_slide(self.banner, position=2, heading='ACME-TEST Later', starts_at=timezone.now() + hour)
        html = render()
        self.assertLess(html.index('ACME-TEST First'), html.index('ACME-TEST Second'))
        self.assertNotIn('ACME-TEST Later', html)
        self.assertNotIn('<script>alert(1)</script>', html)
        self.assertIn('&lt;script&gt;alert(1)&lt;/script&gt;', html)
        self.assertIn('href="/acme-test/sale/"', html)
        self.assertIn('Shop now', html)
        self.assertIn('background-color: #112233', html)
        self.assertIn('color: #445566', html)

    def test_no_button_for_broken_link_and_mobile_source_when_set(self):
        slide = make_slide(self.banner, heading='ACME-TEST', button_text='Shop', link_type='url',
                           link_url='/acme-test/', alt_text='ACME-TEST alt')
        slide.link_url = 'javascript:alert(1)'  # bypasses form validation, as bad stored data would
        slide.mobile_image = image_file('m.png')
        slide.save()
        html = render()
        self.assertNotIn('javascript:', html)
        self.assertNotIn('Shop', html)
        self.assertIn('<source media="(max-width: 767.98px)"', html)
        self.assertIn('alt="ACME-TEST alt"', html)
```

- [ ] **Step 2: Run the tests to confirm they fail**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.banners.tests.test_banner_tags --noinput`
Expected: FAIL. The old tag renders hidden slides and an empty `<section>`, and the old template uses `banner_image.content|safe`, which no longer exists.

- [ ] **Step 3: Rewrite `apps/dashboard/banners/templatetags/banner_tags.py`**

```python
import logging

from django import template
from django.template.loader import render_to_string
from django.utils import timezone
from oscar.core.loading import get_model

from apps.dashboard.banners import services

logger = logging.getLogger(__name__)
register = template.Library()

Banner = get_model('banners', 'Banner')


@register.simple_tag(takes_context=True)
def render_banner(context, banner_slug):
    """The banner with this slug, showing only the slides that are live now. Renders nothing otherwise."""
    try:
        banner = Banner.objects.get(slug=banner_slug)
    except Banner.DoesNotExist:
        logger.debug('No banner with slug %s', banner_slug)
        return ''
    slides = services.live_slides(banner, timezone.now())
    if not slides:
        return ''
    return render_to_string('banners/banner.html', {'banner': banner, 'slides': slides},
                            request=context.get('request'))
```

- [ ] **Step 4: Rewrite `apps/dashboard/banners/templates/banners/banner.html`**

```django
{# Storefront carousel (Cartzilla markup, used by the eggs theme). All text is auto-escaped: never add |safe. #}
<section class="cz-carousel cz-controls-lg">
    <div class="cz-carousel-inner" data-carousel-options="{&quot;mode&quot;: &quot;gallery&quot;, &quot;responsive&quot;: {&quot;0&quot;:{&quot;nav&quot;:true, &quot;controls&quot;: false},&quot;992&quot;:{&quot;nav&quot;:false, &quot;controls&quot;: true}}}">
        {% for slide in slides %}
        <div class="px-lg-5" style="background-color: {{ slide.color }};">
            <div class="d-lg-flex justify-content-between align-items-center pl-lg-4">
                <picture class="d-block order-lg-2 mr-lg-n5 flex-shrink-0">
                    {% if slide.mobile_image_url %}<source media="(max-width: 767.98px)" srcset="{{ slide.mobile_image_url }}">{% endif %}
                    <img class="d-block mw-100" src="{{ slide.image_url }}" alt="{{ slide.alt }}">
                </picture>
                <div class="position-relative mx-auto mr-lg-n5 py-5 px-4 mb-lg-5 order-lg-1" style="max-width: 42rem; z-index: 10; color: {{ slide.text_color }};">
                    {% if slide.heading %}<h2 class="display-4 font-weight-light mb-3" style="color: inherit;">{{ slide.heading }}</h2>{% endif %}
                    {% if slide.subheading %}<p class="lead mb-4">{{ slide.subheading }}</p>{% endif %}
                    {% if slide.url %}<a class="btn btn-primary" href="{{ slide.url }}">{{ slide.button_text }}</a>{% endif %}
                </div>
            </div>
        </div>
        {% endfor %}
    </div>
</section>
```

- [ ] **Step 5: Run the tests**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.banners --noinput`
Expected: all tests PASS.

- [ ] **Step 6: Commit**

```bash
git add apps/dashboard/banners/templatetags/banner_tags.py apps/dashboard/banners/templates/banners/banner.html apps/dashboard/banners/tests/test_banner_tags.py
git commit -m "fix(banners): storefront shows only live slides with escaped content (#50)"
```

---

### Task 6: Staff-only views, URLs, preview and redirects

**Files:**
- Modify: `apps/dashboard/banners/views.py` (whole file)
- Modify: `apps/dashboard/banners/apps.py` (whole file)
- Create: `apps/dashboard/banners/templates/banners/dashboard/banner_preview.html`
- Create (placeholder pages, completed in Tasks 7 and 8): `banner_list.html`, `banner_editor.html` in `apps/dashboard/banners/templates/banners/dashboard/`
- Modify: `e_store_primzel/settings/base.py` (the Banners sidebar children, around lines 146–155)
- Delete:
  - `apps/dashboard/banners/tables.py`
  - in `apps/dashboard/banners/templates/banners/dashboard/`: `banner-listing.html`, `create-banners.html`, `slide-form.html`, `slide_confirm_delete.html`, and `partials/actions.html`
- Create: `apps/dashboard/banners/tests/test_views.py`

**Interfaces:**
- Consumes:
  - `services.*` (Task 4).
  - `JsonApiView`, `StaffRequiredMixin`, `error_response`, `InvalidData` and `ConflictError` (Task 1).
  - The `banners/banner.html` partial (Task 5).
- Produces URL names in `dashboard:dashboard_banners:`. Tasks 7 and 8 use these names and the context keys below:
  - `banner-list`, `banner-create` (POST JSON; GET redirects to the list), `banner-editor`, `banner-update`, `banner-delete`, `banner-preview`;
  - `slide-list` (GET JSON; POST creates a slide), `slide-reorder`, `slide-update`, `slide-image`, `slide-delete`.
- Editor context:
  - `banner`;
  - `placement`;
  - `link_types` (`LINK_TYPE_CHOICES`);
  - `target_types` (all choices except URL);
  - `image_fields` (list of `(kind, label, hint)`);
  - `strings` (dict).
- List context: `summaries` and `strings`.

- [ ] **Step 1: Write the failing tests**

`apps/dashboard/banners/tests/test_views.py`:

```python
import json

from django.urls import reverse
from django_tenants.test.client import TenantClient

from apps.dashboard.banners.tests.utils import (Banner, Slide, TenantTestCase, image_file, make_banner, make_slide,
                                                make_user)

NS = 'dashboard:dashboard_banners:'


class ViewTestCase(TenantTestCase):
    def setUp(self):
        super().setUp()
        self.client = TenantClient(self.tenant)
        self.staff = make_user('acme-test-staff', staff=True)
        self.banner = make_banner()

    def post_json(self, name, payload, *args, client=None):
        return (client or self.client).post(reverse(NS + name, args=args), data=json.dumps(payload),
                                            content_type='application/json')

    def version(self):
        self.banner.refresh_from_db()
        return self.banner.version


class AccessTests(ViewTestCase):
    def urls(self):
        slide = make_slide(self.banner)
        b, s = self.banner.pk, slide.pk
        gets = [reverse(NS + 'banner-list'), reverse(NS + 'banner-editor', args=(b,)),
                reverse(NS + 'slide-list', args=(b,)), reverse(NS + 'banner-preview', args=(b,)),
                '/dashboard/banners/{}/slide/'.format(b)]
        posts = [reverse(NS + 'banner-create'), reverse(NS + 'banner-update', args=(b,)),
                 reverse(NS + 'banner-delete', args=(b,)), reverse(NS + 'slide-list', args=(b,)),
                 reverse(NS + 'slide-reorder', args=(b,)), reverse(NS + 'slide-update', args=(b, s)),
                 reverse(NS + 'slide-image', args=(b, s)), reverse(NS + 'slide-delete', args=(b, s))]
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
                    self.assertEqual(self.client.post(url, data='{}', content_type='application/json').status_code,
                                     403)

    def test_anonymous_users_are_sent_to_login(self):
        gets, _ = self.urls()
        for url in gets:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 302)

    def test_csrf_is_enforced(self):
        client = TenantClient(self.tenant, enforce_csrf_checks=True)
        client.force_login(self.staff)
        self.assertEqual(self.post_json('banner-create', {'title': 'ACME-TEST'}, client=client).status_code, 403)


class PageTests(ViewTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.staff)

    def test_list_and_editor_pages(self):
        make_slide(self.banner, heading='ACME-TEST Heading')
        response = self.client.get(reverse(NS + 'banner-list'))
        self.assertContains(response, 'acme-test-banner')
        response = self.client.get(reverse(NS + 'banner-editor', args=(self.banner.pk,)))
        self.assertContains(response, 'id="banner-editor"')
        self.assertEqual(self.client.get(reverse(NS + 'banner-editor', args=(999999,))).status_code, 404)

    def test_old_urls_redirect(self):
        b = self.banner.pk
        for old, new in (('/dashboard/banners/create/', reverse(NS + 'banner-list')),
                         ('/dashboard/banners/{}/slide/'.format(b), reverse(NS + 'banner-editor', args=(b,))),
                         ('/dashboard/banners/{}/slide/5/update'.format(b), reverse(NS + 'banner-editor', args=(b,))),
                         ('/dashboard/banners/{}/slide/5/delete/'.format(b),
                          reverse(NS + 'banner-editor', args=(b,)))):
            with self.subTest(old=old):
                self.assertRedirects(self.client.get(old), new, status_code=301, fetch_redirect_response=False)

    def test_preview_shows_slides_live_at_the_given_time(self):
        make_slide(self.banner, heading='ACME-TEST Now')
        make_slide(self.banner, heading='ACME-TEST Future', starts_at='2099-01-01T00:00')
        url = reverse(NS + 'banner-preview', args=(self.banner.pk,))
        response = self.client.get(url)
        self.assertContains(response, 'ACME-TEST Now')
        self.assertNotContains(response, 'ACME-TEST Future')
        self.assertEqual(response['X-Frame-Options'], 'SAMEORIGIN')
        response = self.client.get(url + '?at=2099-01-02T10:00')
        self.assertContains(response, 'ACME-TEST Future')
        self.assertEqual(self.client.get(url + '?at=not-a-date').status_code, 200)


class ApiTests(ViewTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.staff)

    def test_banner_create_rename_delete(self):
        response = self.post_json('banner-create', {'title': 'ACME-TEST New'})
        self.assertEqual(response.status_code, 200)
        banner = Banner.objects.get(pk=response.json()['id'])
        self.assertEqual(response.json()['url'], banner.get_absolute_url())
        self.assertEqual(self.post_json('banner-create', {'title': ''}).status_code, 400)
        self.assertEqual(self.post_json('banner-update', {'title': 'ACME-TEST R'}, banner.pk).json()['title'],
                         'ACME-TEST R')
        self.assertEqual(self.post_json('banner-delete', {}, banner.pk).json(), {'deleted_slides': 0})
        self.assertEqual(self.post_json('banner-delete', {}, banner.pk).status_code, 404)

    def test_slide_lifecycle(self):
        response = self.post_json('slide-list', {'version': self.version()}, self.banner.pk)
        slide_id = response.json()['slide']['id']
        data = self.client.get(reverse(NS + 'slide-list', args=(self.banner.pk,))).json()
        self.assertEqual(data['version'], self.version())
        self.assertEqual(data['slides'][0]['status'], 'no_image')
        response = self.post_json('slide-update', {'version': self.version(), 'heading': 'ACME-TEST H',
                                                   'is_visible': True, 'color': '#FFFFFF',
                                                   'text_color': '#222222'}, self.banner.pk, slide_id)
        self.assertEqual(response.status_code, 200, response.content)
        other = make_slide(self.banner)
        response = self.post_json('slide-reorder', {'version': self.version(), 'order': [other.pk, slide_id]},
                                  self.banner.pk)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.post_json('slide-reorder', {'version': self.version(), 'order': [other.pk]},
                                        self.banner.pk).status_code, 400)
        self.assertEqual(self.post_json('slide-delete', {'version': self.version()}, self.banner.pk,
                                        slide_id).status_code, 200)

    def test_stale_version_is_409_and_foreign_slide_is_404(self):
        slide = make_slide(self.banner)
        response = self.post_json('slide-delete', {'version': 'old'}, self.banner.pk, slide.pk)
        self.assertEqual(response.status_code, 409)
        other = make_banner('ACME-TEST Other')
        response = self.post_json('slide-delete', {'version': other.version}, other.pk, slide.pk)
        self.assertEqual(response.status_code, 404)

    def test_validation_errors_are_400_with_fields(self):
        slide = make_slide(self.banner)
        response = self.post_json('slide-update', {'version': self.version(), 'button_text': 'Shop',
                                                   'link_type': 'url', 'link_url': 'javascript:x',
                                                   'color': '#FFFFFF', 'text_color': '#222222'},
                                  self.banner.pk, slide.pk)
        self.assertEqual(response.status_code, 400)
        self.assertIn('link_url', response.json()['errors'])

    def test_image_upload_and_remove(self):
        slide = make_slide(self.banner, image=False)
        url = reverse(NS + 'slide-image', args=(self.banner.pk, slide.pk))
        response = self.client.post(url, {'version': self.version(), 'kind': 'desktop', 'file': image_file()})
        self.assertEqual(response.status_code, 200, response.content)
        slide.refresh_from_db()
        self.assertTrue(slide.image)
        response = self.client.post(url, {'version': self.version(), 'kind': 'desktop', 'remove': '1'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.post(url, {'version': self.version(), 'kind': 'desktop'}).status_code, 400)
        self.assertEqual(self.client.post(url, {'version': 'old', 'kind': 'desktop',
                                                'file': image_file()}).status_code, 409)
        self.assertEqual(Slide.objects.get(pk=slide.pk).image.name, '')
```

- [ ] **Step 2: Run the tests to confirm they fail**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.banners.tests.test_views --noinput`
Expected: ERROR, `NoReverseMatch` for `banner-list`.

- [ ] **Step 3: Rewrite `apps/dashboard/banners/views.py`**

```python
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
```

- [ ] **Step 4: Rewrite `apps/dashboard/banners/apps.py`**

```python
from django.urls import path
from django.utils.translation import gettext_lazy as _
from oscar.core.application import OscarDashboardConfig


class BannersConfig(OscarDashboardConfig):
    name = 'apps.dashboard.banners'
    verbose_name = _('Banners')
    namespace = 'banners'
    # Staff only, for every URL (including the unnamed legacy redirects).
    default_permissions = ['is_staff']
    permissions_map = {}

    def get_urls(self):
        from apps.dashboard.banners import views
        urls = [
            path('', views.BannerListView.as_view(), name='banner-list'),
            path('create/', views.BannerCreateView.as_view(), name='banner-create'),
            path('<int:banner_id>/', views.BannerEditorView.as_view(), name='banner-editor'),
            path('<int:banner_id>/update/', views.BannerUpdateView.as_view(), name='banner-update'),
            path('<int:banner_id>/delete/', views.BannerDeleteView.as_view(), name='banner-delete'),
            path('<int:banner_id>/preview/', views.BannerPreviewView.as_view(), name='banner-preview'),
            path('<int:banner_id>/slides/', views.SlideListView.as_view(), name='slide-list'),
            path('<int:banner_id>/slides/reorder/', views.SlideReorderView.as_view(), name='slide-reorder'),
            path('<int:banner_id>/slides/<int:slide_id>/', views.SlideUpdateView.as_view(), name='slide-update'),
            path('<int:banner_id>/slides/<int:slide_id>/image/', views.SlideImageView.as_view(), name='slide-image'),
            path('<int:banner_id>/slides/<int:slide_id>/delete/', views.SlideDeleteView.as_view(),
                 name='slide-delete'),
            # Old form pages, from before the editor.
            path('<int:banner_id>/slide/', views.legacy_redirect),
            path('<int:banner_id>/slide/<int:pk>/update', views.legacy_redirect),
            path('<int:banner_id>/slide/<int:pk>/delete/', views.legacy_redirect),
        ]
        return self.post_process_urls(urls)
```

- [ ] **Step 5: Create the preview template and placeholder pages**

`apps/dashboard/banners/templates/banners/dashboard/banner_preview.html`:

```django
{% extends 'oscar/base.html' %}
{% load i18n static %}

{% block title %}{% trans "Banner preview" %}{% endblock %}

{# Oscar's own storefront CSS (Bootstrap 4). No theme scripts run here, so slides are shown side by side, one per view. #}
{% block styles %}
    <link rel="stylesheet" href="{% static 'oscar/css/styles.css' %}">
{% endblock %}

{% block extrastyles %}
    {{ block.super }}
    <style>
        .cz-carousel-inner { display: flex; overflow-x: auto; scroll-snap-type: x mandatory; }
        .cz-carousel-inner > * { flex: 0 0 100%; scroll-snap-align: start; }
    </style>
{% endblock %}

{% block layout %}
    {% if slides %}
        {% include 'banners/banner.html' %}
    {% else %}
        <p class="p-3 text-muted">{% trans "Nothing to show: no slide is live at this time." %}</p>
    {% endif %}
{% endblock %}
```

`banner_list.html` (placeholder, replaced in Task 7):

```django
{% extends 'oscar/dashboard/layout.html' %}
{% block dashboard_content %}<div id="banner-list">{% for summary in summaries %}<p>{{ summary.banner.title }} {{ summary.banner.slug }}</p>{% endfor %}</div>{% endblock %}
```

`banner_editor.html` (placeholder, replaced in Task 8):

```django
{% extends 'oscar/dashboard/layout.html' %}
{% block dashboard_content %}<div id="banner-editor">{{ banner.title }}</div>{% endblock %}
```

- [ ] **Step 6: Update the sidebar and remove the old pages**

In `e_store_primzel/settings/base.py`, replace the Settings group's two banner children:

```python
            {
                'label': _('Banners'),
                'url_name': 'dashboard:dashboard_banners:banners-listing',
            },
            {
                'label': _('New Banner'),
                'url_name': 'dashboard:dashboard_banners:banners-create',
            }
```

with:

```python
            {
                'label': _('Banners'),
                'url_name': 'dashboard:dashboard_banners:banner-list',
            },
```

Then:

```bash
git rm apps/dashboard/banners/tables.py \
  apps/dashboard/banners/templates/banners/dashboard/banner-listing.html \
  apps/dashboard/banners/templates/banners/dashboard/create-banners.html \
  apps/dashboard/banners/templates/banners/dashboard/slide-form.html \
  apps/dashboard/banners/templates/banners/dashboard/slide_confirm_delete.html \
  apps/dashboard/banners/templates/banners/dashboard/partials/actions.html
grep -rn "banners-listing\|banners-create\|slide-create\|BannerTable" --include=*.py --include=*.html apps templates e_store_primzel
```

Expected: the grep prints nothing.

- [ ] **Step 7: Run the tests**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.banners apps.dashboard.configurable_menu apps.dashboard.tests --noinput`
Expected: all tests PASS.

- [ ] **Step 8: Commit**

```bash
git add -A apps/dashboard/banners e_store_primzel/settings/base.py
git commit -m "feat(banners): staff-only banner API, image upload, preview and new URLs (#50)"
```

---

### Task 7: Banners list page

**Files:**
- Modify: `apps/dashboard/banners/templates/banners/dashboard/banner_list.html` (replace the placeholder)
- Create: `apps/dashboard/banners/static/banners/banner-list.js`, `copy-slug.js`, `banner-editor.css`
- Test: `apps/dashboard/banners/tests/test_views.py` (add one test)

**Interfaces:**
- Consumes: the list context from Task 6 (`summaries`, `strings`), and the URL names `banner-create`, `banner-update`, `banner-delete` and `banner-editor`.
- Produces:
  - `copy-slug.js`: any `[data-action=copy-slug]` button copies the `[data-role=slug]` input inside its closest `[data-copy-scope]`. The button's `data-copied-text` is shown briefly afterwards.
  - `banner-editor.css`: styles for both pages.

- [ ] **Step 1: Add a failing page test**

Append to `PageTests` in `apps/dashboard/banners/tests/test_views.py`:

```python
    def test_list_page_shows_cards_with_counts_slug_and_placement(self):
        make_slide(self.banner)
        make_slide(self.banner, is_visible=False)
        make_banner('Main Banner')
        response = self.client.get(reverse(NS + 'banner-list'))
        self.assertContains(response, 'data-copy-scope')
        self.assertContains(response, 'value="acme-test-banner"')
        self.assertContains(response, '2 slides · 1 live')
        self.assertContains(response, 'Home page')
        self.assertContains(response, 'banners/banner-list.js')
```

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.banners.tests.test_views.PageTests --noinput`
Expected: FAIL, because `data-copy-scope` is not found.

- [ ] **Step 2: Write `apps/dashboard/banners/templates/banners/dashboard/banner_list.html`**

```django
{% extends 'oscar/dashboard/layout.html' %}
{% load i18n static %}

{% block title %}{% trans "Banners" %} | {{ block.super }}{% endblock %}

{% block extrastyles %}
    {{ block.super }}
    <link rel="stylesheet" href="{% static 'banners/banner-editor.css' %}">
{% endblock %}

{% block breadcrumbs %}
    <nav aria-label="breadcrumb">
        <ol class="breadcrumb">
            <li class="breadcrumb-item"><a href="{% url 'dashboard:index' %}">{% trans "Dashboard" %}</a></li>
            <li class="breadcrumb-item active" aria-current="page">{% trans "Banners" %}</li>
        </ol>
    </nav>
{% endblock %}

{% block headertext %}{% trans "Banners" %}{% endblock %}

{% block dashboard_content %}
<div id="banner-list" data-create-url="{% url 'dashboard:dashboard_banners:banner-create' %}">
    {% csrf_token %}
    <div class="d-flex justify-content-between align-items-center mb-3">
        <p class="text-muted mb-0">{% trans "Themes show a banner by its slug. The home page shows the banner with the slug main-banner." %}</p>
        <button type="button" class="btn btn-primary" data-toggle="modal" data-target="#new-banner-modal">{% trans "New banner" %}</button>
    </div>
    <div class="alert alert-danger d-none" data-role="message" role="alert"></div>

    {% if summaries %}
        <div class="row">
        {% for summary in summaries %}{% with banner=summary.banner %}
            <div class="col-md-6 col-xl-4 mb-4">
                <div class="card h-100 banner-card" data-copy-scope
                     data-update-url="{% url 'dashboard:dashboard_banners:banner-update' banner.pk %}"
                     data-delete-url="{% url 'dashboard:dashboard_banners:banner-delete' banner.pk %}"
                     data-title="{{ banner.title }}" data-count="{{ summary.slide_count }}"
                     data-placement="{{ summary.placement|default:'' }}">
                    <a class="banner-card-thumb" href="{{ banner.get_absolute_url }}" tabindex="-1" aria-hidden="true">
                        {% if summary.thumbnail_url %}<img src="{{ summary.thumbnail_url }}" alt="">{% else %}<span class="text-muted">{% trans "No image yet" %}</span>{% endif %}
                    </a>
                    <div class="card-body">
                        <h3 class="h5 card-title mb-2" data-role="title">
                            <a href="{{ banner.get_absolute_url }}">{{ banner.title }}</a>
                            {% if summary.placement %}<span class="badge badge-info ml-1">{{ summary.placement }}</span>{% endif %}
                        </h3>
                        <form class="mb-2 d-none" data-role="rename-form">
                            <label class="sr-only" for="rename-{{ banner.pk }}">{% trans "Banner title" %}</label>
                            <div class="input-group input-group-sm">
                                <input id="rename-{{ banner.pk }}" class="form-control" name="title" value="{{ banner.title }}" maxlength="255" required>
                                <div class="input-group-append">
                                    <button class="btn btn-primary" type="submit">{% trans "Save" %}</button>
                                    <button class="btn btn-secondary" type="button" data-action="cancel-rename">{% trans "Cancel" %}</button>
                                </div>
                            </div>
                            <small class="form-text text-muted">{% trans "The slug stays the same." %}</small>
                        </form>
                        <div class="input-group input-group-sm mb-2 banner-slug">
                            <div class="input-group-prepend"><span class="input-group-text">{% trans "Slug" %}</span></div>
                            <input class="form-control" value="{{ banner.slug }}" readonly data-role="slug" aria-label="{% trans 'Slug' %}">
                            <div class="input-group-append">
                                <button class="btn btn-outline-secondary" type="button" data-action="copy-slug" data-copied-text="{% trans 'Copied' %}">{% trans "Copy" %}</button>
                            </div>
                        </div>
                        <p class="small text-muted mb-0">
                            {% blocktranslate with live=summary.live_count count counter=summary.slide_count %}{{ counter }} slide · {{ live }} live{% plural %}{{ counter }} slides · {{ live }} live{% endblocktranslate %}<br>
                            {% trans "Updated" %} {{ banner.updated_at|date:"SHORT_DATETIME_FORMAT" }}
                        </p>
                    </div>
                    <div class="card-footer bg-white text-right text-nowrap">
                        <a class="btn btn-sm btn-primary" href="{{ banner.get_absolute_url }}">{% trans "Edit" %}</a>
                        <button type="button" class="btn btn-sm btn-outline-secondary" data-action="rename">{% trans "Rename" %}</button>
                        <button type="button" class="btn btn-sm btn-outline-danger" data-action="delete">{% trans "Delete" %}</button>
                    </div>
                </div>
            </div>
        {% endwith %}{% endfor %}
        </div>
    {% else %}
        <p class="text-muted">{% trans "No banners yet. Create your first banner." %}</p>
    {% endif %}

    <div class="modal fade" id="new-banner-modal" tabindex="-1" role="dialog" aria-labelledby="new-banner-title" aria-hidden="true">
        <div class="modal-dialog" role="document">
            <form class="modal-content" data-role="create-form" novalidate>
                <div class="modal-header">
                    <h5 class="modal-title" id="new-banner-title">{% trans "New banner" %}</h5>
                    <button type="button" class="close" data-dismiss="modal" aria-label="{% trans 'Close' %}"><span aria-hidden="true">&times;</span></button>
                </div>
                <div class="modal-body">
                    <label for="new-banner-input">{% trans "Title" %}</label>
                    <input id="new-banner-input" class="form-control" name="title" maxlength="255" required>
                    <small class="form-text text-muted">{% trans "The slug is made from the title and never changes." %}</small>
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
{{ strings|json_script:"banner-list-strings" }}
{% endblock %}

{% block extrascripts %}
    {{ block.super }}
    <script src="{% static 'banners/copy-slug.js' %}"></script>
    <script src="{% static 'banners/banner-list.js' %}"></script>
{% endblock %}
```

- [ ] **Step 3: Write `apps/dashboard/banners/static/banners/copy-slug.js`**

```js
/* "Copy" buttons next to a banner's slug (list and editor pages). */
(function ($) {
  'use strict';

  $(document).on('click', '[data-action=copy-slug]', function () {
    var $button = $(this);
    var $input = $button.closest('[data-copy-scope]').find('[data-role=slug]');
    var done = function () {
      var original = $button.data('label') || $button.text();
      $button.data('label', original).text($button.data('copiedText'));
      setTimeout(function () { $button.text(original); }, 1500);
    };
    if (navigator.clipboard && window.isSecureContext) {
      navigator.clipboard.writeText($input.val()).then(done);
    } else {
      $input.trigger('select');
      if (document.execCommand('copy')) { done(); }
    }
  });
})(jQuery);
```

- [ ] **Step 4: Write `apps/dashboard/banners/static/banners/banner-list.js`**

```js
/* Banners list: create (modal), rename (inline), delete. User content is only ever set with .text()/.val(). */
(function ($) {
  'use strict';

  $(function () {
    var $root = $('#banner-list');
    if (!$root.length) { return; }
    var strings = JSON.parse(document.getElementById('banner-list-strings').textContent);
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

    function showError(xhr) { $message.text(firstError(xhr)).removeClass('d-none'); }

    function format(template, values) {
      return template.replace(/%\((\w+)\)s/g, function (_, key) { return values[key]; });
    }

    var $createForm = $root.find('[data-role=create-form]');
    $('#new-banner-modal').on('shown.bs.modal', function () { $('#new-banner-input').trigger('focus'); });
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

    $root.on('click', '.banner-card [data-action]', function () {
      var $card = $(this).closest('.banner-card');
      var action = $(this).data('action');
      if (action === 'rename') {
        $card.find('[data-role=title]').addClass('d-none');
        $card.find('[data-role=rename-form]').removeClass('d-none').find('input').trigger('focus').trigger('select');
      } else if (action === 'cancel-rename') {
        $card.find('[data-role=rename-form]').addClass('d-none');
        $card.find('[data-role=title]').removeClass('d-none');
      } else if (action === 'delete') {
        var values = {title: $card.data('title'), count: $card.data('count'), placement: $card.data('placement')};
        var template = values.placement ? strings.confirmDeletePlaced : strings.confirmDelete;
        if (window.confirm(format(template, values))) {
          post($card.data('deleteUrl')).done(function () { window.location.reload(); }).fail(showError);
        }
      }
    });

    $root.on('submit', '[data-role=rename-form]', function (event) {
      event.preventDefault();
      var $card = $(this).closest('.banner-card');
      post($card.data('updateUrl'), {title: $.trim($(this).find('[name=title]').val())})
        .done(function () { window.location.reload(); }).fail(showError);
    });

    $root.on('keydown', '[data-role=rename-form] input', function (event) {
      if (event.key === 'Escape') { $(this).closest('.banner-card').find('[data-action=cancel-rename]').trigger('click'); }
    });
  });
})(jQuery);
```

- [ ] **Step 5: Write `apps/dashboard/banners/static/banners/banner-editor.css`**

```css
/* Banners list and editor. */
.banner-card-thumb { display: flex; align-items: center; justify-content: center; height: 9rem; background: #f1f3f5; overflow: hidden; }
.banner-card-thumb img { width: 100%; height: 100%; object-fit: cover; }
.banner-slug { max-width: 24rem; }

.banner-editor ol.banner-slides { list-style: none; margin: 0; padding: 0; }
.banner-editor .banner-row {
  display: flex; align-items: center; gap: .75rem; padding: .4rem .5rem; margin: .25rem 0;
  border: 1px solid #dee2e6; border-radius: .25rem; background: #fff; cursor: pointer;
}
.banner-editor .banner-row:focus { outline: 2px solid #80bdff; outline-offset: 1px; }
.banner-editor .banner-row.active { border-color: #007bff; background: #e7f1ff; }
.banner-editor .banner-handle { cursor: move; color: #6c757d; padding: 0 .25rem; user-select: none; }
.banner-editor .banner-thumb {
  width: 96px; height: 40px; object-fit: cover; border-radius: .2rem; flex-shrink: 0;
  background: #f1f3f5; color: #adb5bd; display: inline-flex; align-items: center; justify-content: center;
}
.banner-editor .banner-text { min-width: 0; }
.banner-editor .banner-title { font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.banner-editor .banner-when { font-size: .8rem; color: #6c757d; }
.banner-editor .banner-actions { margin-left: auto; white-space: nowrap; }
.banner-editor .banner-placeholder { height: 3rem; margin: .25rem 0; border: 2px dashed #007bff; border-radius: .25rem; }
.banner-editor .banner-drop { display: flex; align-items: center; gap: .5rem; padding: .5rem; border: 2px dashed #ced4da; border-radius: .25rem; }
.banner-editor .banner-drop.is-over { border-color: #007bff; background: #e7f1ff; }
.banner-editor .banner-image-thumb { width: 96px; height: 48px; object-fit: cover; border-radius: .2rem; }
.banner-editor .banner-legacy { white-space: pre-wrap; max-height: 10rem; overflow: auto; font-size: .8rem; margin: .5rem 0 0; }
.banner-editor .banner-toast { display: none; position: fixed; right: 1.5rem; bottom: 1.5rem; z-index: 2050; min-width: 14rem; }
.banner-editor .banner-preview { display: block; width: 100%; height: 26rem; border: 0; margin: 0 auto; transition: width .2s; }
.banner-editor .banner-preview.is-mobile { width: 390px; max-width: 100%; }
body.dragging, body.dragging * { cursor: move !important; }
li.banner-slide.dragged { position: absolute; opacity: .6; z-index: 2000; }
```

- [ ] **Step 6: Run the tests**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.banners --noinput`
Expected: all tests PASS.

- [ ] **Step 7: Check the page in the browser**

Open `http://<tenant host>/dashboard/banners/` while signed in as a staff user in the local dev stack. Check:
1. The cards show a thumbnail, the slide counts, the slug, and the "Home page" badge on `main-banner`.
2. **New banner** creates a banner and opens the editor URL. For now the editor is still the placeholder page.
3. **Rename** keeps the slug. **Copy** copies the slug and shows "Copied".
4. **Delete** asks for confirmation, with the placement warning on `main-banner`.
5. The browser console has no errors.

- [ ] **Step 8: Commit**

```bash
git add apps/dashboard/banners/templates/banners/dashboard/banner_list.html apps/dashboard/banners/static apps/dashboard/banners/tests/test_views.py
git commit -m "feat(banners): banners list page with cards, inline rename and slug copy (#50)"
```

---

### Task 8: Banner editor page

**Files:**
- Modify: `apps/dashboard/banners/templates/banners/dashboard/banner_editor.html` (replace the placeholder)
- Create: `apps/dashboard/banners/static/banners/banner-editor.js`
- Test: `apps/dashboard/banners/tests/test_views.py` (add one test)

**Interfaces:**
- Consumes:
  - The editor context from Task 6.
  - The slide JSON keys from Task 4.
  - The URL names from Task 6.
  - `dashboard:configurable_menu:link-targets`, which returns select2 results: `?type=category|product|page&q=` → `{results: [{id, text}]}`.
  - `copy-slug.js` and `banner-editor.css` from Task 7.

- [ ] **Step 1: Add a failing page test**

Append to `PageTests` in `apps/dashboard/banners/tests/test_views.py`:

```python
    def test_editor_page_wires_urls_and_strings(self):
        response = self.client.get(reverse(NS + 'banner-editor', args=(self.banner.pk,)))
        b = self.banner.pk
        for url in (reverse(NS + 'slide-list', args=(b,)), reverse(NS + 'slide-reorder', args=(b,)),
                    reverse(NS + 'slide-update', args=(b, 0)), reverse(NS + 'slide-image', args=(b, 0)),
                    reverse(NS + 'slide-delete', args=(b, 0)), reverse(NS + 'banner-preview', args=(b,)),
                    reverse('dashboard:configurable_menu:link-targets')):
            with self.subTest(url=url):
                self.assertContains(response, '"{}"'.format(url))
        self.assertContains(response, 'id="banner-editor-strings"')
        self.assertContains(response, 'banners/banner-editor.js')
        self.assertContains(response, 'value="acme-test-banner"')
```

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.banners.tests.test_views.PageTests --noinput`
Expected: FAIL. The placeholder page has no URLs.

- [ ] **Step 2: Write `apps/dashboard/banners/templates/banners/dashboard/banner_editor.html`**

```django
{% extends 'oscar/dashboard/layout.html' %}
{% load i18n static %}

{% block title %}{{ banner.title }} | {% trans "Banners" %} | {{ block.super }}{% endblock %}

{% block extrastyles %}
    {{ block.super }}
    <link rel="stylesheet" href="{% static 'banners/banner-editor.css' %}">
{% endblock %}

{% block breadcrumbs %}
    <nav aria-label="breadcrumb">
        <ol class="breadcrumb">
            <li class="breadcrumb-item"><a href="{% url 'dashboard:index' %}">{% trans "Dashboard" %}</a></li>
            <li class="breadcrumb-item"><a href="{% url 'dashboard:dashboard_banners:banner-list' %}">{% trans "Banners" %}</a></li>
            <li class="breadcrumb-item active" aria-current="page">{{ banner.title }}</li>
        </ol>
    </nav>
{% endblock %}

{% block headertext %}
    {{ banner.title }}
    {% if placement %}<span class="badge badge-info align-middle">{{ placement }}</span>{% endif %}
{% endblock %}

{% block dashboard_content %}
<div id="banner-editor" class="banner-editor"
     data-slides-url="{% url 'dashboard:dashboard_banners:slide-list' banner.pk %}"
     data-update-url="{% url 'dashboard:dashboard_banners:slide-update' banner.pk 0 %}"
     data-reorder-url="{% url 'dashboard:dashboard_banners:slide-reorder' banner.pk %}"
     data-delete-url="{% url 'dashboard:dashboard_banners:slide-delete' banner.pk 0 %}"
     data-image-url="{% url 'dashboard:dashboard_banners:slide-image' banner.pk 0 %}"
     data-targets-url="{% url 'dashboard:configurable_menu:link-targets' %}"
     data-preview-url="{% url 'dashboard:dashboard_banners:banner-preview' banner.pk %}">
    {% csrf_token %}

    <div class="d-flex flex-wrap align-items-center mb-3">
        <div class="input-group input-group-sm banner-slug mr-auto mb-2" data-copy-scope>
            <div class="input-group-prepend"><span class="input-group-text">{% trans "Slug" %}</span></div>
            <input class="form-control" value="{{ banner.slug }}" readonly data-role="slug" aria-label="{% trans 'Slug' %}">
            <div class="input-group-append">
                <button type="button" class="btn btn-outline-secondary" data-action="copy-slug" data-copied-text="{% trans 'Copied' %}">{% trans "Copy" %}</button>
            </div>
        </div>
        <button type="button" class="btn btn-primary mb-2" data-action="add-slide">+ {% trans "Add slide" %}</button>
    </div>

    <div class="alert banner-toast" data-role="toast" role="status" aria-live="polite"></div>

    <div class="row">
        <div class="col-lg-6 mb-3">
            <div class="card">
                <div class="card-body">
                    <div data-role="slides" aria-label="{% trans 'Slides' %}"></div>
                    <p class="small text-muted mt-3 mb-0">
                        {% trans "Drag ☰ to reorder. Keyboard: ↑/↓ to move focus, Enter to edit, Alt+↑/↓ to move, Delete to remove." %}
                    </p>
                </div>
            </div>
        </div>
        <div class="col-lg-6 mb-3">
            <p class="text-muted" data-role="panel-empty">{% trans "Select a slide to edit it, or add a new one." %}</p>
            <div class="card" data-role="panel" hidden>
                <div class="card-header font-weight-bold">{% trans "Edit slide" %}</div>
                <div class="card-body">
                    <form data-role="slide-form" class="no-widget-init" novalidate>{# Oscar's dashboard.js would otherwise re-init the pickers without AJAX #}
                        {% for kind, label, hint in image_fields %}
                            <div class="form-group" data-image-kind="{{ kind }}">
                                <label for="slide-image-{{ kind }}">{{ label }}</label>
                                <div class="banner-drop" data-role="drop">
                                    <img data-role="image-preview" class="banner-image-thumb" alt="" hidden>
                                    <div class="custom-file">
                                        <input type="file" class="custom-file-input" id="slide-image-{{ kind }}" accept="image/jpeg,image/png,image/webp" aria-describedby="slide-image-{{ kind }}-help">
                                        <label class="custom-file-label" for="slide-image-{{ kind }}">{% trans "Drop an image here or choose…" %}</label>
                                    </div>
                                    <button type="button" class="btn btn-sm btn-link text-danger" data-action="remove-image" hidden>{% trans "Remove" %}</button>
                                </div>
                                <small id="slide-image-{{ kind }}-help" class="form-text text-muted">{{ hint }}</small>
                                <div class="invalid-feedback d-block" data-role="image-error"></div>
                            </div>
                        {% endfor %}
                        <div class="form-group">
                            <label for="slide-alt">{% trans "Alt text" %} <small class="text-muted">{% trans "(describes the image; defaults to the heading)" %}</small></label>
                            <input id="slide-alt" name="alt_text" class="form-control" maxlength="255">
                            <div class="invalid-feedback" data-error-for="alt_text"></div>
                        </div>
                        <div class="form-group">
                            <label for="slide-heading">{% trans "Heading" %}</label>
                            <input id="slide-heading" name="heading" class="form-control" maxlength="120">
                            <div class="invalid-feedback" data-error-for="heading"></div>
                        </div>
                        <div class="form-group">
                            <label for="slide-subheading">{% trans "Subheading" %}</label>
                            <input id="slide-subheading" name="subheading" class="form-control" maxlength="255">
                            <div class="invalid-feedback" data-error-for="subheading"></div>
                        </div>
                        <div class="form-group">
                            <label for="slide-button">{% trans "Button text" %}</label>
                            <input id="slide-button" name="button_text" class="form-control" maxlength="40">
                            <div class="invalid-feedback" data-error-for="button_text"></div>
                        </div>
                        <fieldset class="form-group">
                            <legend class="col-form-label pt-0">{% trans "Button links to" %}</legend>
                            <div class="custom-control custom-radio custom-control-inline">
                                <input type="radio" id="slide-type-none" name="link_type" value="" class="custom-control-input">
                                <label class="custom-control-label" for="slide-type-none">{% trans "No button" %}</label>
                            </div>
                            {% for value, label in link_types %}
                                <div class="custom-control custom-radio custom-control-inline">
                                    <input type="radio" id="slide-type-{{ value }}" name="link_type" value="{{ value }}" class="custom-control-input">
                                    <label class="custom-control-label" for="slide-type-{{ value }}">{{ label }}</label>
                                </div>
                            {% endfor %}
                            <div class="invalid-feedback d-block" data-error-for="link_type"></div>
                        </fieldset>
                        {% for value, label in target_types %}
                            <div class="form-group" data-link-field="{{ value }}" hidden>
                                <label for="slide-{{ value }}">{{ label }}</label>
                                <select id="slide-{{ value }}" name="link_{{ value }}" class="form-control" data-target-type="{{ value }}"></select>
                                <div class="invalid-feedback d-block" data-error-for="link_{{ value }}"></div>
                            </div>
                        {% endfor %}
                        <div class="form-group" data-link-field="url" hidden>
                            <label for="slide-url">{% trans "URL" %}</label>
                            <input id="slide-url" name="link_url" class="form-control" maxlength="500" placeholder="https://… or /path" aria-describedby="slide-url-help">
                            <small id="slide-url-help" class="form-text text-muted">{% trans "Starts with https://, http:// or /" %}</small>
                            <div class="invalid-feedback d-block" data-error-for="link_url"></div>
                        </div>
                        <div class="form-row">
                            <div class="form-group col">
                                <label for="slide-color">{% trans "Background" %}</label>
                                <input type="color" id="slide-color" name="color" class="form-control">
                                <div class="invalid-feedback d-block" data-error-for="color"></div>
                            </div>
                            <div class="form-group col">
                                <label for="slide-text-color">{% trans "Text" %}</label>
                                <input type="color" id="slide-text-color" name="text_color" class="form-control">
                                <div class="invalid-feedback d-block" data-error-for="text_color"></div>
                            </div>
                        </div>
                        <div class="custom-control custom-switch mb-3">
                            <input type="checkbox" class="custom-control-input" id="slide-visible" name="is_visible">
                            <label class="custom-control-label" for="slide-visible">{% trans "Visible" %}</label>
                        </div>
                        <div class="form-row">
                            <div class="form-group col">
                                <label for="slide-starts">{% trans "Show from" %} <small class="text-muted">{% trans "(optional)" %}</small></label>
                                <input type="datetime-local" id="slide-starts" name="starts_at" class="form-control">
                                <div class="invalid-feedback d-block" data-error-for="starts_at"></div>
                            </div>
                            <div class="form-group col">
                                <label for="slide-ends">{% trans "Show until" %} <small class="text-muted">{% trans "(optional)" %}</small></label>
                                <input type="datetime-local" id="slide-ends" name="ends_at" class="form-control">
                                <div class="invalid-feedback d-block" data-error-for="ends_at"></div>
                            </div>
                        </div>
                        <details data-role="legacy" hidden>
                            <summary class="small">{% trans "Original content (from the old editor)" %}</summary>
                            <pre class="banner-legacy" data-role="legacy-text"></pre>
                        </details>
                        <div class="invalid-feedback d-block" data-error-for="__all__"></div>
                        <div class="d-flex mt-3">
                            <button type="button" class="btn btn-outline-danger" data-action="delete-selected">{% trans "Delete" %}</button>
                            <button type="button" class="btn btn-link" data-action="cancel">{% trans "Close" %}</button>
                            <button type="submit" class="btn btn-primary ml-auto">{% trans "Save" %}</button>
                        </div>
                    </form>
                </div>
            </div>
        </div>
    </div>

    <div class="card">
        <div class="card-header d-flex flex-wrap align-items-center">
            <span class="mr-3">{% trans "Preview" %} <small class="text-muted">{% trans "(only slides live at that time, as on the store)" %}</small></span>
            <div class="btn-group btn-group-sm mr-3" role="group" aria-label="{% trans 'Preview size' %}">
                <button type="button" class="btn btn-outline-secondary active" data-preview-mode="desktop" aria-pressed="true">{% trans "Desktop" %}</button>
                <button type="button" class="btn btn-outline-secondary" data-preview-mode="mobile" aria-pressed="false">{% trans "Mobile" %}</button>
            </div>
            <label class="mb-0 mr-2 small" for="preview-at">{% trans "As of" %}</label>
            <input type="datetime-local" id="preview-at" class="form-control form-control-sm w-auto mr-1" data-role="preview-at">
            <button type="button" class="btn btn-sm btn-link" data-action="preview-now">{% trans "Now" %}</button>
        </div>
        <iframe data-role="preview" class="banner-preview" title="{% trans 'Storefront banner preview' %}" sandbox="allow-same-origin"></iframe>
    </div>
</div>
{{ strings|json_script:"banner-editor-strings" }}
{% endblock %}

{% block extrascripts %}
    {{ block.super }}
    <script src="{% static 'banners/copy-slug.js' %}"></script>
    <script src="{% static 'banners/banner-editor.js' %}"></script>
{% endblock %}
```

- [ ] **Step 3: Write `apps/dashboard/banners/static/banners/banner-editor.js`**

```js
/* Banner editor: slide list (drag or keyboard reorder), edit panel, image uploads and preview.
   Uses jQuery, jquery-sortable and select2, which the Oscar dashboard layout already loads.
   Every change is saved at once; after each save (or error) the slides are reloaded from the server,
   so the server stays the source of truth. User content is only ever inserted with .text() or .val(). */
(function ($) {
  'use strict';

  var IMAGE_TYPES = ['image/jpeg', 'image/png', 'image/webp'];
  var MAX_IMAGE_BYTES = 5 * 1024 * 1024;
  var STATUS_BADGES = {
    live: 'badge-success', scheduled: 'badge-info', ended: 'badge-dark', hidden: 'badge-secondary',
    no_image: 'badge-danger'
  };
  var TEXT_FIELDS = ['heading', 'subheading', 'button_text', 'alt_text', 'link_url'];

  function format(template, values) {
    return template.replace(/%\((\w+)\)s/g, function (_, key) { return values[key]; });
  }

  /* "2030-01-02T09:00:00" -> "2030-01-02T09:00", the value a datetime-local input takes. */
  function inputTime(iso) { return iso ? iso.slice(0, 16) : ''; }

  function BannerEditor(element, strings) {
    var data = $(element).data();
    this.$root = $(element);
    this.strings = strings;
    this.urls = {
      slides: data.slidesUrl, update: data.updateUrl, reorder: data.reorderUrl, remove: data.deleteUrl,
      image: data.imageUrl, targets: data.targetsUrl, preview: data.previewUrl
    };
    this.csrf = this.$root.find('input[name=csrfmiddlewaretoken]').val();
    this.$list = this.$root.find('[data-role=slides]');
    this.$panel = this.$root.find('[data-role=panel]');
    this.$panelEmpty = this.$root.find('[data-role=panel-empty]');
    this.$form = this.$root.find('[data-role=slide-form]');
    this.$preview = this.$root.find('[data-role=preview]');
    this.$previewAt = this.$root.find('[data-role=preview-at]');
    this.$toast = this.$root.find('[data-role=toast]');
    this.version = null;
    this.slides = [];
    this.byId = {};
    this.selectedId = null;
    this.focusId = null;
    this.renders = 0;
    this.bind();
    this.initPickers();
    this.load();
  }

  BannerEditor.prototype.slideUrl = function (template, id) {
    return template.replace(/\/slides\/0\//, '/slides/' + id + '/');
  };

  BannerEditor.prototype.title = function (slide) { return slide.heading || this.strings.untitled; };

  /* ---------- server ---------- */

  BannerEditor.prototype.post = function (url, payload) {
    var self = this;
    return $.ajax({
      url: url, method: 'POST', contentType: 'application/json', dataType: 'json',
      data: JSON.stringify($.extend({version: this.version}, payload || {})),
      headers: {'X-CSRFToken': this.csrf}
    }).fail(function (xhr) { self.handleError(xhr); });
  };

  BannerEditor.prototype.handleError = function (xhr) {
    var errors = (xhr.responseJSON || {}).errors || {};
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
    this.load();
  };

  BannerEditor.prototype.load = function () {
    var self = this;
    return $.getJSON(this.urls.slides).done(function (data) {
      self.version = data.version;
      self.slides = data.slides;
      self.byId = {};
      data.slides.forEach(function (slide) { self.byId[slide.id] = slide; });
      if (self.selectedId && !self.byId[self.selectedId]) { self.closePanel(); }
      self.render();
      self.refreshPreview();
    });
  };

  /* ---------- slide list ---------- */

  BannerEditor.prototype.render = function () {
    var self = this;
    var $old = this.$list.children('ol.banner-slides');
    if ($old.length && $old.data('sortable')) { $old.sortable('destroy'); }
    this.$list.empty();
    if (!this.slides.length) {
      this.$list.append($('<p class="text-muted mb-0">').text(this.strings.empty));
      return;
    }
    var $ol = $('<ol class="banner-slides">');
    this.slides.forEach(function (slide, index) { $ol.append(self.buildRow(slide, index)); });
    this.$list.append($ol);
    this.initSortable($ol);
    if (this.focusId && this.byId[this.focusId]) {
      this.$list.find('li[data-id=' + this.focusId + '] > .banner-row').trigger('focus');
    }
  };

  BannerEditor.prototype.button = function (action, text, extraClass) {
    return $('<button type="button">').addClass(extraClass || 'dropdown-item').attr('data-action', action).text(text);
  };

  BannerEditor.prototype.buildRow = function (slide, index) {
    var s = this.strings;
    var a = s.actions;
    var $li = $('<li class="banner-slide">').attr('data-id', slide.id);
    var $row = $('<div class="banner-row" tabindex="0" role="button">')
      .toggleClass('active', slide.id === this.selectedId)
      .attr('aria-label', this.title(slide) + ', ' + s.statuses[slide.status]);
    $row.append($('<span class="banner-handle" aria-hidden="true">').text('☰'));
    if (slide.image_url) {
      $row.append($('<img class="banner-thumb" alt="">').attr('src', slide.image_url));
    } else {
      $row.append($('<span class="banner-thumb" aria-hidden="true">').text('?'));
    }
    var $text = $('<span class="banner-text">').append($('<span class="banner-title d-block">').text(this.title(slide)));
    if (slide.status === 'scheduled' && slide.starts_at) {
      $text.append($('<span class="banner-when d-block">')
        .text(format(s.from, {time: inputTime(slide.starts_at).replace('T', ' ')})));
    }
    $row.append($text);
    $row.append($('<span class="badge">').addClass(STATUS_BADGES[slide.status]).text(s.statuses[slide.status]));
    if (slide.broken) { $row.append($('<span class="badge badge-warning">').text(s.broken)); }
    var $menu = $('<div class="dropdown-menu dropdown-menu-right">')
      .append(this.button('move-up', a.moveUp).prop('disabled', index === 0))
      .append(this.button('move-down', a.moveDown).prop('disabled', index === this.slides.length - 1))
      .append('<div class="dropdown-divider"></div>')
      .append(this.button('delete', a.delete).addClass('text-danger'));
    $row.append($('<span class="banner-actions dropdown">')
      .append($('<button type="button" class="btn btn-sm btn-light" data-toggle="dropdown" aria-haspopup="true" aria-expanded="false">')
        .attr('aria-label', a.more).text('⋯'))
      .append($menu));
    return $li.append($row);
  };

  BannerEditor.prototype.initSortable = function ($ol) {
    var self = this;
    this.renders += 1;
    $ol.sortable({
      group: 'banner-slides-' + this.renders,
      nested: false,
      handle: '.banner-handle',
      itemSelector: 'li.banner-slide',
      containerSelector: 'ol.banner-slides',
      placeholder: '<li class="banner-placeholder"></li>',
      onDrop: function ($item, container, _super, event) {
        _super($item, container, _super, event);
        self.reorder(self.listedOrder(), +$item.data('id'));
      }
    });
  };

  BannerEditor.prototype.listedOrder = function () {
    return this.$list.find('li.banner-slide').map(function () { return +$(this).data('id'); }).get();
  };

  BannerEditor.prototype.currentOrder = function () {
    return this.slides.map(function (slide) { return slide.id; });
  };

  BannerEditor.prototype.reorder = function (order, focusId) {
    var self = this;
    this.focusId = focusId;
    if (order.join() === this.currentOrder().join()) { return; }
    this.post(this.urls.reorder, {order: order}).done(function () {
      self.toast(self.strings.reordered, 'success');
      self.load();
    });
  };

  BannerEditor.prototype.move = function (id, delta) {
    var order = this.currentOrder();
    var from = order.indexOf(id);
    var to = from + delta;
    if (from < 0 || to < 0 || to >= order.length) { return; }
    order.splice(to, 0, order.splice(from, 1)[0]);
    this.reorder(order, id);
  };

  BannerEditor.prototype.addSlide = function () {
    var self = this;
    this.post(this.urls.slides).done(function (response) {
      self.toast(self.strings.created, 'success');
      self.load().done(function () { self.select(response.slide.id); });
    });
  };

  BannerEditor.prototype.deleteSlide = function (id) {
    var self = this;
    var slide = this.byId[id];
    if (!slide || !window.confirm(format(this.strings.confirmDelete, {label: this.title(slide)}))) { return; }
    this.post(this.slideUrl(this.urls.remove, id)).done(function () {
      if (self.selectedId === id) { self.closePanel(); }
      self.toast(self.strings.deleted, 'success');
      self.load();
    });
  };

  /* ---------- panel ---------- */

  BannerEditor.prototype.initPickers = function () {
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

  BannerEditor.prototype.setLinkType = function (type) {
    this.$form.find('[name=link_type]').prop('checked', false).filter('[value="' + type + '"]').prop('checked', true);
    this.$form.find('[data-link-field]').each(function () {
      $(this).prop('hidden', $(this).data('linkField') !== type);
    });
  };

  BannerEditor.prototype.setPicker = function (type, id, label) {
    var $select = this.$form.find('select[data-target-type=' + type + ']');
    $select.empty();
    if (id) { $select.append(new Option(label, id, true, true)); }
    $select.trigger('change');
  };

  BannerEditor.prototype.fillForm = function (slide) {
    var self = this;
    var $f = this.$form;
    this.clearFieldErrors();
    TEXT_FIELDS.forEach(function (name) { $f.find('[name=' + name + ']').val(slide[name] || ''); });
    ['category', 'product', 'page'].forEach(function (type) {
      var current = slide.link_type === type;
      self.setPicker(type, current ? slide.target_id : null, current ? slide.target_label : '');
    });
    $f.find('[name=color]').val((slide.color || '#ffffff').toLowerCase());
    $f.find('[name=text_color]').val((slide.text_color || '#222222').toLowerCase());
    $f.find('[name=is_visible]').prop('checked', slide.visible);
    $f.find('[name=starts_at]').val(inputTime(slide.starts_at));
    $f.find('[name=ends_at]').val(inputTime(slide.ends_at));
    this.setLinkType(slide.link_type || '');
    this.fillImage('desktop', slide.image_url);
    this.fillImage('mobile', slide.mobile_image_url);
    var $legacy = $f.find('[data-role=legacy]');
    $legacy.prop('hidden', !slide.legacy_content);
    $legacy.find('[data-role=legacy-text]').text(slide.legacy_content || '');
  };

  BannerEditor.prototype.fillImage = function (kind, url) {
    var $field = this.$form.find('[data-image-kind=' + kind + ']');
    var $label = $field.find('.custom-file-label');
    if (!$label.data('original')) { $label.data('original', $label.text()); }
    $label.text($label.data('original'));
    $field.find('input[type=file]').val('');
    $field.find('[data-role=image-preview]').prop('hidden', !url).attr('src', url || '');
    $field.find('[data-action=remove-image]').prop('hidden', !url);
    $field.find('[data-role=image-error]').text('');
  };

  BannerEditor.prototype.checkFile = function (file) {
    if (IMAGE_TYPES.indexOf(file.type) === -1) { return this.strings.badType; }
    if (file.size > MAX_IMAGE_BYTES) { return this.strings.tooBig; }
    return null;
  };

  /* Uploads (or removes, when file is null) one image. Unsaved text in the panel is kept. */
  BannerEditor.prototype.sendImage = function (kind, file) {
    var self = this;
    var id = this.selectedId;
    var $error = this.$form.find('[data-image-kind=' + kind + '] [data-role=image-error]');
    $error.text('');
    var problem = file ? this.checkFile(file) : null;
    if (problem) { $error.text(problem); return; }
    var form = new FormData();
    form.append('version', this.version);
    form.append('kind', kind);
    if (file) { form.append('file', file); } else { form.append('remove', '1'); }
    $.ajax({
      url: this.slideUrl(this.urls.image, id), method: 'POST', data: form, dataType: 'json',
      processData: false, contentType: false, headers: {'X-CSRFToken': this.csrf}
    }).done(function () {
      self.toast(file ? self.strings.imageSaved : self.strings.imageRemoved, 'success');
      self.load().done(function () {
        var slide = self.byId[id];
        if (slide && self.selectedId === id) {
          self.fillImage('desktop', slide.image_url);
          self.fillImage('mobile', slide.mobile_image_url);
        }
      });
    }).fail(function (xhr) {
      var errors = (xhr.responseJSON && xhr.responseJSON.errors) || {};
      if (xhr.status === 400 && errors.image) {
        $error.text(errors.image.join(' '));
        return;
      }
      self.handleError(xhr);
    });
  };

  BannerEditor.prototype.select = function (id) {
    this.selectedId = id;
    this.focusId = id;
    this.$list.find('.banner-row.active').removeClass('active');
    this.$list.find('li[data-id=' + id + '] > .banner-row').addClass('active');
    this.fillForm(this.byId[id]);
    this.$panelEmpty.prop('hidden', true);
    this.$panel.prop('hidden', false);
  };

  BannerEditor.prototype.closePanel = function () {
    this.selectedId = null;
    this.$panel.prop('hidden', true);
    this.$panelEmpty.prop('hidden', false);
    this.$list.find('.banner-row.active').removeClass('active');
  };

  BannerEditor.prototype.formData = function () {
    var $f = this.$form;
    var type = $f.find('[name=link_type]:checked').val() || '';
    var picked = function (name) { return type === name ? ($f.find('[name=link_' + name + ']').val() || null) : null; };
    var text = function (name) { return $.trim($f.find('[name=' + name + ']').val()); };
    return {
      heading: text('heading'),
      subheading: text('subheading'),
      button_text: text('button_text'),
      alt_text: text('alt_text'),
      link_type: type,
      link_category: picked('category'),
      link_product: picked('product'),
      link_page: picked('page'),
      link_url: type === 'url' ? text('link_url') : '',
      color: $f.find('[name=color]').val(),
      text_color: $f.find('[name=text_color]').val(),
      is_visible: $f.find('[name=is_visible]').is(':checked'),
      starts_at: $f.find('[name=starts_at]').val() || null,
      ends_at: $f.find('[name=ends_at]').val() || null
    };
  };

  BannerEditor.prototype.save = function () {
    var self = this;
    if (!this.selectedId) { return; }
    this.clearFieldErrors();
    this.post(this.slideUrl(this.urls.update, this.selectedId), this.formData()).done(function () {
      self.toast(self.strings.saved, 'success');
      self.load();
    });
  };

  BannerEditor.prototype.clearFieldErrors = function () {
    this.$form.find('.is-invalid').removeClass('is-invalid');
    this.$form.find('[data-error-for]').text('');
  };

  BannerEditor.prototype.showFieldErrors = function (errors) {
    var self = this;
    var shown = false;
    if (!this.selectedId) { return false; }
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

  /* ---------- feedback and preview ---------- */

  BannerEditor.prototype.toast = function (message, kind) {
    var $toast = this.$toast;
    clearTimeout(this.toastTimer);
    $toast.attr('class', 'alert banner-toast alert-' + kind).text(message).show();
    this.toastTimer = setTimeout(function () { $toast.fadeOut(200); }, kind === 'success' ? 2000 : 5000);
  };

  BannerEditor.prototype.refreshPreview = function () {
    var url = this.urls.preview + '?v=' + encodeURIComponent(this.version);
    var at = this.$previewAt.val();
    if (at) { url += '&at=' + encodeURIComponent(at); }
    this.$preview.attr('src', url);
  };

  /* ---------- events ---------- */

  BannerEditor.prototype.bind = function () {
    var self = this;
    var kindOf = function (element) { return $(element).closest('[data-image-kind]').data('imageKind'); };

    this.$root.on('click', '[data-action=add-slide]', function () { self.addSlide(); });

    this.$list.on('click', '[data-action]', function (event) {
      event.stopPropagation();
      if ($(this).prop('disabled')) { return; }
      var id = +$(this).closest('li.banner-slide').data('id');
      var action = $(this).data('action');
      if (action === 'move-up') { self.move(id, -1); }
      else if (action === 'move-down') { self.move(id, 1); }
      else if (action === 'delete') { self.deleteSlide(id); }
    });
    this.$list.on('click', '.banner-row', function (event) {
      if ($(event.target).closest('.banner-actions, .banner-handle').length) { return; }
      self.select(+$(this).closest('li.banner-slide').data('id'));
    });
    this.$list.on('keydown', '.banner-row', function (event) {
      if (event.target !== this) { return; }
      var id = +$(this).closest('li.banner-slide').data('id');
      var key = event.key;
      if (event.altKey && key === 'ArrowUp') { self.move(id, -1); }
      else if (event.altKey && key === 'ArrowDown') { self.move(id, 1); }
      else if (key === 'ArrowUp' || key === 'ArrowDown') {
        var $rows = self.$list.find('.banner-row');
        var next = $rows.index(this) + (key === 'ArrowUp' ? -1 : 1);
        if (next >= 0 && next < $rows.length) { $rows.eq(next).trigger('focus'); }
      }
      else if (key === 'Enter' || key === ' ') { self.select(id); }
      else if (key === 'Delete') { self.deleteSlide(id); }
      else { return; }
      event.preventDefault();
    });

    this.$form.on('change', '[name=link_type]', function () { self.setLinkType($(this).val()); });
    this.$form.on('submit', function (event) { event.preventDefault(); self.save(); });
    this.$form.on('change', 'input[type=file]', function () {
      if (this.files && this.files[0] && self.selectedId) {
        $(this).siblings('.custom-file-label').text(this.files[0].name);
        self.sendImage(kindOf(this), this.files[0]);
      }
    });
    this.$form.on('dragover dragenter', '[data-role=drop]', function (event) {
      event.preventDefault();
      $(this).addClass('is-over');
    });
    this.$form.on('dragleave dragend', '[data-role=drop]', function () { $(this).removeClass('is-over'); });
    this.$form.on('drop', '[data-role=drop]', function (event) {
      event.preventDefault();
      $(this).removeClass('is-over');
      var files = event.originalEvent.dataTransfer && event.originalEvent.dataTransfer.files;
      if (files && files[0] && self.selectedId) { self.sendImage(kindOf(this), files[0]); }
    });
    this.$form.on('click', '[data-action=remove-image]', function () {
      if (self.selectedId && window.confirm(self.strings.confirmRemoveImage)) { self.sendImage(kindOf(this), null); }
    });
    this.$form.on('click', '[data-action=cancel]', function () { self.closePanel(); });
    this.$form.on('click', '[data-action=delete-selected]', function () {
      if (self.selectedId) { self.deleteSlide(self.selectedId); }
    });

    this.$root.on('click', '[data-preview-mode]', function () {
      self.$preview.toggleClass('is-mobile', $(this).data('previewMode') === 'mobile');
      self.$root.find('[data-preview-mode]').removeClass('active').attr('aria-pressed', 'false');
      $(this).addClass('active').attr('aria-pressed', 'true');
    });
    this.$previewAt.on('change', function () { self.refreshPreview(); });
    this.$root.on('click', '[data-action=preview-now]', function () {
      self.$previewAt.val('');
      self.refreshPreview();
    });
  };

  $(function () {
    var element = document.getElementById('banner-editor');
    if (element) {
      new BannerEditor(element, JSON.parse(document.getElementById('banner-editor-strings').textContent));
    }
  });
})(jQuery);
```

- [ ] **Step 4: Run the tests**

Run: `docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.banners --noinput`
Expected: all tests PASS.

- [ ] **Step 5: Check the editor in the browser**

Sign in as a staff user in the local dev stack and open a banner's editor from `/dashboard/banners/`. Check:
1. **Add slide** adds an "Untitled" card with the **No image** badge, and opens it in the panel.
2. Drop a PNG on the Desktop image box. It uploads, shows a thumbnail, and the badge becomes **Hidden**. Then:
   - Turn **Visible** on and **Save**: the badge becomes **Live** and the preview shows the slide.
   - Drop a 6 MB file or a `.gif`: the message appears under the box and nothing is uploaded.
3. Heading `<b>ACME-TEST</b>` is shown literally in the list and in the preview.
4. **Button links to → URL** with `javascript:alert(1)` shows an error under URL. A category picker searches categories.
5. Set **Show from** to tomorrow: the badge becomes **Scheduled** with "from …". Setting **As of** to tomorrow plus one hour shows the slide in the preview.
6. Drag a card to reorder. Then move it with Alt+↑/↓ on a focused card. Check the order persists after reload.
7. **Mobile** narrows the preview, and the mobile image is used when one is set.
8. Open the editor in two tabs. Save in one, then save in the other: the second shows "changed by someone else" and reloads.
9. A migrated slide shows "Original content (from the old editor)" with the old HTML as plain text.
10. The browser console has no errors.

- [ ] **Step 6: Commit**

```bash
git add apps/dashboard/banners/templates/banners/dashboard/banner_editor.html apps/dashboard/banners/static/banners/banner-editor.js apps/dashboard/banners/tests/test_views.py
git commit -m "feat(banners): interactive banner editor page (#50)"
```

---

### Task 9: Full verification and storefront check

**Files:** none changed, unless a check fails.

- [ ] **Step 1: Run every affected test suite and the migration check**

```bash
docker exec -w /src/backend com.oscar.store python3 manage.py test apps.dashboard.tests apps.dashboard.banners apps.dashboard.configurable_menu --noinput
docker exec -w /src/backend com.oscar.store python3 manage.py makemigrations --check --dry-run
docker exec -w /src/backend com.oscar.store python3 manage.py check
```

Expected: all tests PASS, `No changes detected`, and `System check identified no issues`.

- [ ] **Step 2: Search for leftover unsafe output in banner templates**

Run: `grep -rn "|safe\|innerHTML\|\.html(" apps/dashboard/banners`
Expected: no output.

- [ ] **Step 3: Check the storefront on an eggs-theme tenant in local dev**

Open the home page of a local tenant that uses the eggs theme and has a `main-banner`. Check:
1. Only live slides show, in the editor's order.
2. The carousel controls still work (the theme's `cz-carousel` script).
3. On a narrow window the mobile image is used.
4. A slide without a working link shows no button.
5. The migrated slides look acceptable. Note any that need manual touch-up for the PR description.

- [ ] **Step 4: Open the pull request**

Push the branch and open a PR against `master` titled `Interactive banner editor and safe storefront banners (#50)`. The description includes:
- a summary;
- the security notes (AC-3/AC-6, SI-10, AU-2/AU-12; no new dependencies);
- the manual QA checklist from Task 8 Step 5 and Task 9 Step 3, with results;
- the follow-up: removing `legacy_content`, which needs confirmation.

End the description with the required attribution line.

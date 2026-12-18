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


def api_response(fn):
    """Run fn() -> dict and map the result to a JSON response. The one place errors become status codes."""
    try:
        return JsonResponse(fn())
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


class JsonApiView(StaffRequiredMixin, View):
    """POST-only JSON endpoint. Subclasses implement handle(request, data, **url_kwargs) -> dict."""
    http_method_names = ['post']

    def post(self, request, *args, **kwargs):
        return api_response(lambda: self.handle(request, parse_json(request), **kwargs))

    def handle(self, request, data, **kwargs):
        raise NotImplementedError

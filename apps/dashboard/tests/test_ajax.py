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
        factory = RequestFactory()
        if method == 'get':
            request = factory.get('/')
        else:
            request = factory.post('/', data=json.dumps({'k': 'v'}), content_type='application/json')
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

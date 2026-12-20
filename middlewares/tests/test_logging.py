"""HeadersLoggingMiddleware (DEBUG only) must never write credentials or session data to logs or stdout."""
import contextlib
import io

from django.http import HttpResponse
from django.test import RequestFactory, SimpleTestCase

from middlewares.logging import HeadersLoggingMiddleware

SECRETS = {
    'HTTP_COOKIE': 'sessionid=acme-test-session-secret; csrftoken=acme-test-csrf-cookie',
    'HTTP_AUTHORIZATION': 'Bearer acme-test-bearer-secret',
    'HTTP_PROXY_AUTHORIZATION': 'Basic acme-test-proxy-secret',
    'HTTP_X_CSRFTOKEN': 'acme-test-csrf-header',
    'HTTP_X_API_TOKEN': 'acme-test-api-token',
    'HTTP_X_AUTH_TOKEN': 'acme-test-auth-token',
    'HTTP_X_FORWARDED_FOR': '203.0.113.99',
    'HTTP_REFERER': 'https://acme-test.example/reset/?token=acme-test-referer-token',
}


class HeadersLoggingTests(SimpleTestCase):
    def run_middleware(self, response=None):
        response = response or HttpResponse('ok')
        response['X-Acme-Test-Token'] = 'acme-test-response-token'
        response.set_cookie('sessionid', 'acme-test-set-cookie-secret')
        request = RequestFactory().get('/dashboard/?key=acme-test-query-secret', HTTP_USER_AGENT='acme-test-agent',
                                       HTTP_ACCEPT='text/html', **SECRETS)
        middleware = HeadersLoggingMiddleware(lambda req: response)
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout), self.assertLogs('primzel.requests', level='DEBUG') as logs:
            middleware(request)
        return '\n'.join(logs.output) + stdout.getvalue()

    def test_sensitive_headers_never_reach_the_logs(self):
        output = self.run_middleware()
        for secret in ['acme-test-session-secret', 'acme-test-csrf-cookie', 'acme-test-bearer-secret',
                       'acme-test-proxy-secret', 'acme-test-csrf-header', 'acme-test-api-token',
                       'acme-test-auth-token', '203.0.113.99', 'acme-test-referer-token',
                       'acme-test-set-cookie-secret', 'acme-test-response-token', 'acme-test-query-secret',
                       '127.0.0.1']:
            with self.subTest(secret=secret):
                self.assertNotIn(secret, output)

    def test_safe_headers_are_still_logged(self):
        output = self.run_middleware()
        self.assertIn('HTTP_USER_AGENT=acme-test-agent', output)
        self.assertIn('HTTP_ACCEPT=text/html', output)
        self.assertIn('GET http://testserver/dashboard/', output)
        self.assertIn('Content-Type: text/html', output)
        self.assertIn('200', output)

    def test_nothing_is_printed_to_stdout(self):
        response = HttpResponse('ok')
        request = RequestFactory().get('/', **SECRETS)
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout), self.assertLogs('primzel.requests', level='DEBUG'):
            HeadersLoggingMiddleware(lambda req: response)(request)
        self.assertEqual(stdout.getvalue(), '')

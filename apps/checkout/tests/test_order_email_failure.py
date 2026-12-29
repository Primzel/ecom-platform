"""A placed order stays placed when its confirmation email cannot be sent.

Oscar sends the email after payment is taken and the order is saved. Before this, an SMTP failure there reached
Oscar's catch-all, which told the customer the order had failed and restored the basket, inviting a second payment.
"""
from unittest import mock

from django.contrib.messages.storage.fallback import FallbackStorage
from django.test import RequestFactory

from apps.catalogue.tests.utils import TenantTestCase
from apps.checkout.views import PaymentDetailsView

DISPATCH = 'oscar.apps.order.utils.OrderDispatcher.send_order_placed_email_for_user'


class OrderEmailFailureTests(TenantTestCase):
    def _view(self):
        request = RequestFactory().post('/checkout/preview/')
        request.session = {}
        request._messages = FallbackStorage(request)
        view = PaymentDetailsView()
        view.request = request
        view.checkout_session = mock.Mock()
        return view

    def _place(self, error):
        view = self._view()
        order = mock.Mock(id=1, number='ACME-TEST-100001')
        with mock.patch(DISPATCH, side_effect=error) as dispatch, \
                mock.patch.object(view, 'get_message_context', return_value={}), \
                mock.patch.object(view, 'send_signal'), \
                mock.patch.object(view, 'get_success_url', return_value='/checkout/thank-you/'), \
                self.assertLogs('apps.checkout.views', level='ERROR') as logs:
            response = view.handle_successful_order(order)
        dispatch.assert_called_once()
        return view, response, logs

    def test_smtp_refused_still_completes_the_order(self):
        view, response, _ = self._place(ConnectionRefusedError(111, 'Connection refused'))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response['Location'], '/checkout/thank-you/')
        view.checkout_session.flush.assert_called_once()
        self.assertEqual(view.request.session['checkout_order_id'], 1)

    def test_failure_is_logged_without_the_exception_text(self):
        # SMTP errors can carry recipient addresses: log the order number and error type only.
        _, _, logs = self._place(ConnectionRefusedError(111, 'customer@acme-test.invalid refused'))
        self.assertEqual(len(logs.output), 1)
        self.assertIn('ACME-TEST-100001', logs.output[0])
        self.assertIn('ConnectionRefusedError', logs.output[0])
        self.assertNotIn('acme-test.invalid', logs.output[0])

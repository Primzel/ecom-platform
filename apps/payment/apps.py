import oscar.apps.payment.apps as apps
from django.core import checks


class PaymentConfig(apps.PaymentConfig):
    name = 'apps.payment'

    def ready(self):
        super().ready()
        from apps.payment.crypto import check_payment_secret_keys
        checks.register(check_payment_secret_keys, checks.Tags.security)

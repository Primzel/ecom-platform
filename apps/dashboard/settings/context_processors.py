from apps.dashboard.settings.models import Setting
from apps.payment.models import PaymentMethod


def store(request):
    return {
        'setting': Setting.current(),
        'payment_methods': PaymentMethod.objects.filter(is_active=True),
    }

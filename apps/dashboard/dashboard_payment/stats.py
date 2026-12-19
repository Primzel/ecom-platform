"""Read-only aggregates for the payments overview. ORM only; every query runs in the current store schema."""
import datetime
from decimal import Decimal

from django.db.models import Count, Sum
from django.utils import timezone
from oscar.core.loading import get_model

Source = get_model('payment', 'Source')

ZERO = Decimal('0.00')


def period_start(days, now=None):
    return (now or timezone.now()) - datetime.timedelta(days=days)


def payments_queryset():
    return Source.objects.select_related('order', 'source_type').order_by('-order__date_placed', '-pk')


def _in_period(start):
    return Source.objects.filter(order__date_placed__gte=start)


def totals_by_currency(start):
    rows = (_in_period(start).values('currency')
            .annotate(orders=Count('order', distinct=True), collected=Sum('amount_debited'),
                      refunded=Sum('amount_refunded'))
            .order_by('currency'))
    result = []
    for row in rows:
        collected, refunded = row['collected'] or ZERO, row['refunded'] or ZERO
        result.append({'currency': row['currency'], 'orders': row['orders'], 'collected': collected,
                       'refunded': refunded, 'net': collected - refunded})
    return result


def totals_by_method(start):
    rows = (_in_period(start).values('source_type__name', 'currency')
            .annotate(orders=Count('order', distinct=True), collected=Sum('amount_debited'),
                      refunded=Sum('amount_refunded'))
            .order_by('source_type__name', 'currency'))
    return [{'method': row['source_type__name'], 'currency': row['currency'], 'orders': row['orders'],
             'collected': row['collected'] or ZERO, 'refunded': row['refunded'] or ZERO} for row in rows]


def recent_payments(limit=10):
    return payments_queryset()[:limit]

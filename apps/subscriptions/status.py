import datetime

TRIAL, ACTIVE, GRACE, EXPIRED, SUSPENDED, NONE, PUBLIC = (
    'trial', 'active', 'grace', 'expired', 'suspended', 'none', 'public')


def today():
    """The one place "today" comes from (USE_TZ is False). Tests patch this."""
    return datetime.date.today()


def status_of(subscription, day=None):
    if subscription is None:
        return NONE
    day = day or today()
    if subscription.suspended_at:
        return SUSPENDED
    if day <= subscription.current_period_end:
        return TRIAL if subscription.tier.is_trial else ACTIVE
    if subscription.grace_until and day <= subscription.grace_until:
        return GRACE
    return EXPIRED

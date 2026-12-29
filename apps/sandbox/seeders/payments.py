"""
Payment gateways (shared table) and the store's payment methods.

Credentials come from SEED_* environment variables only. Without them a method gets ``_FAKE_`` placeholders
and stays inactive. Live-looking keys are refused. Values are never printed.
"""
import os

from apps.dashboard.settings.currency import store_currency
from apps.payment.models import PaymentMethod
from apps.sandbox import guards, scenarios
from apps.sandbox.manifest import NEEDS_KEYS, OK
from apps.sandbox.seeders.base import Seeder
from primzel.payment_gateways.models import AvailablePaymentGateway

PLACEHOLDER = '_FAKE_'
CREDENTIAL_FIELDS = ('publishable_key', 'secret_key', 'signing_secret_key')


def placeholders(gateway):
    return {'publishable_key': 'pk_test{}{}'.format(PLACEHOLDER, gateway),
            'secret_key': 'sk_test{}{}'.format(PLACEHOLDER, gateway),
            'signing_secret_key': 'whsec_test{}{}'.format(PLACEHOLDER, gateway)}


def from_environment(env):
    """Credentials named by ``env`` ({field: variable}); refuses live-looking values."""
    values = {}
    for field, variable in env.items():
        value = os.getenv(variable, '').strip()
        guards.check_not_live(variable, value)
        if value:
            values[field] = value
    return values


def is_placeholder(method):
    return method is None or PLACEHOLDER in (method.secret_key or '')


def sandbox_endpoint_ok(scenario):
    """Scenarios with needs_sandbox_endpoint (Easypaisa) are switched on only when the client would not post to
    the production endpoint (#72)."""
    if not scenario.get('needs_sandbox_endpoint'):
        return True
    from primzel.payment_gateways.gateway.easypaisa.client import endpoint_url, is_production_endpoint
    return endpoint_url() is not None and not is_production_endpoint()


def gateways():
    """Gateway rows are shared by every store: create missing ones, never change existing ones."""
    rows = {}
    for slug, name in scenarios.GATEWAYS:
        rows[slug], _ = AvailablePaymentGateway.objects.get_or_create(
            slug=slug, defaults={'name': name, 'is_active': True})
    return rows


class PaymentsSeeder(Seeder):
    name = 'payments'
    depends_on = ('plan',)

    def preflight(self, ctx):
        """Refuse live-looking credentials before anything is written."""
        for scenario in scenarios.PAYMENT_METHODS:
            if ctx.wants(scenario) and scenario.get('env'):
                from_environment(scenario['env'])

    def seed(self, ctx):
        rows = gateways()
        for scenario in scenarios.PAYMENT_METHODS:
            if ctx.wants(scenario):
                status = self.seed_method(scenario, rows[scenario['gateway']])
                ctx.manifest.add('payment', scenario['title'], scenario['purpose'], status)

    def seed_method(self, scenario, gateway):
        method = PaymentMethod.objects.filter(title=scenario['title']).first()
        env = scenario.get('env')
        if env is None:  # cash on delivery: keys are required by the model but unused
            credentials, configured = {'publishable_key': 'ACME-TEST-cod', 'secret_key': 'ACME-TEST-cod-unused',
                                       'signing_secret_key': None}, True
        else:
            credentials = from_environment(env)
            configured = {'publishable_key', 'secret_key'} <= set(credentials)
            if not configured and not is_placeholder(method):
                # Keys entered earlier (by a developer, in the dashboard): keep them, but never live ones.
                for field in CREDENTIAL_FIELDS:
                    guards.check_not_live('{} of "{}"'.format(field, scenario['title']), getattr(method, field))
                credentials, configured = {}, True
            elif not configured:
                credentials = placeholders(gateway.slug)
        values = dict(credentials, payment_gateway=gateway,
                      price_currency=scenario.get('currency') or store_currency(),
                      currency_factory=scenario.get('factor', 1), charges=scenario.get('charges', 0),
                      is_active=scenario['active'] and configured and sandbox_endpoint_ok(scenario))
        if method is None:
            method = PaymentMethod(title=scenario['title'])
        for field, value in values.items():
            setattr(method, field, value)
        method.save()
        return OK if configured else NEEDS_KEYS

    def reset(self, ctx):
        methods = PaymentMethod.objects.filter(title__in=[s['title'] for s in scenarios.PAYMENT_METHODS])
        count = methods.count()
        methods.delete()
        # Gateway rows are shared by every store and are never deleted.
        return {'payment methods': count}

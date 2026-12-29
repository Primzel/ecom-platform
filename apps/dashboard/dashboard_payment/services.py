"""Writes for payment methods. Views stay thin; every rule and the audit trail live here.

Every write checks the user's permission again (in addition to the URL and view checks) and logs IDs, the gateway
slug and changed field names to primzel.audit. Secret values are never logged.
"""
import logging

from django.core.exceptions import PermissionDenied
from django.db import connection, transaction
from oscar.core.loading import get_model

from apps.checkout.gateways import enabled_gateway_slugs
from primzel.payment_gateways.currencies import gateway_supports

PaymentMethod = get_model('payment', 'PaymentMethod')

audit_logger = logging.getLogger('primzel.audit')

VIEW_PERM = 'payment.view_payments_dashboard'
CHANGE_PERM = 'payment.change_paymentmethod'


class GatewayNotAllowed(Exception):
    """The store's tier does not allow this method's gateway, or the gateway is switched off."""


class CurrencyNotSupported(Exception):
    """The method's gateway can't charge in the method's (the store's) currency."""


def user_can(user, perm):
    """Allow active staff with the permission; deny everything else."""
    return bool(user is not None and user.is_authenticated and user.is_active and user.is_staff
                and user.has_perm(perm))


def _denied(action, user, reason, method_id=None):
    audit_logger.warning('payment_method_audit action=%s outcome=denied reason=%s method_id=%s user_id=%s schema=%s',
                         action, reason, method_id if method_id is not None else '-', getattr(user, 'pk', None),
                         connection.schema_name)


def _require(user, action, method_id=None):
    if not user_can(user, CHANGE_PERM):
        _denied(action, user, 'permission', method_id)
        raise PermissionDenied


def _audit(action, user, method, fields):
    audit_logger.info('payment_method_audit action=%s outcome=ok method_id=%s gateway=%s fields=%s user_id=%s '
                      'schema=%s', action, method.pk, method.payment_gateway.slug, ','.join(fields) or '-', user.pk,
                      connection.schema_name)


def gateway_allowed(method):
    gateway = method.payment_gateway
    return gateway.is_active and gateway.slug in enabled_gateway_slugs(connection.tenant)


@transaction.atomic
def save_payment_method(user, form):
    """Create or update from a valid PaymentMethodForm. New methods start inactive."""
    action = 'created' if form.is_new else 'updated'
    _require(user, action, None if form.is_new else form.instance.pk)
    fields = form.changed_field_names()
    method = form.save()
    _audit(action, user, method, fields)
    return method


@transaction.atomic
def set_active(user, method_id, active):
    action = 'activated' if active else 'deactivated'
    _require(user, action, method_id)
    # Lock only this store's row, not the shared gateway row it joins.
    # Secrets are deferred so a toggle never decrypts (deactivate must work when a secret cannot be read).
    method = (PaymentMethod.objects.select_for_update(of=('self',)).select_related('payment_gateway')
              .defer('secret_key', 'signing_secret_key').get(pk=method_id))
    if active and not gateway_allowed(method):
        _denied(action, user, 'gateway_not_allowed', method.pk)
        raise GatewayNotAllowed
    if active and not gateway_supports(method.payment_gateway.slug, method.price_currency):
        _denied(action, user, 'currency_not_supported', method.pk)
        raise CurrencyNotSupported
    if method.is_active != active:
        method.is_active = active
        method.save(update_fields=['is_active'])
        _audit(action, user, method, ['is_active'])
    return method

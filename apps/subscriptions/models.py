import datetime

from django.db import models
from django.db.models import Q
from django.utils.translation import gettext_lazy as _

from apps.subscriptions.registry import FEATURE, LIMIT

KIND_CHOICES = [(FEATURE, _('Feature')), (LIMIT, _('Limit'))]


class Entitlement(models.Model):
    """Synced from apps.subscriptions.registry. Admins may edit label, description and order only."""
    key = models.CharField(max_length=100, unique=True)
    kind = models.CharField(max_length=10, choices=KIND_CHOICES)
    label = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    group = models.CharField(max_length=100)
    display_order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ('group', 'display_order', 'key')

    def __str__(self):
        return '{} ({})'.format(self.label, self.key)


class Tier(models.Model):
    name = models.CharField(max_length=100)
    slug = models.SlugField(max_length=100, unique=True)
    description = models.TextField(blank=True)
    is_public = models.BooleanField(default=False, help_text=_('Listed on the marketing site (later).'))
    is_fallback = models.BooleanField(default=False, help_text=_('Used by stores whose subscription expired.'))
    is_trial = models.BooleanField(default=False)
    grace_days = models.PositiveSmallIntegerField(default=7)
    display_order = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ('display_order', 'name')
        constraints = [
            models.UniqueConstraint(fields=['is_fallback'], condition=Q(is_fallback=True), name='one_fallback_tier'),
        ]

    def __str__(self):
        return self.name

    @classmethod
    def fallback(cls):
        return cls.objects.filter(is_fallback=True).first()


class EntitlementValue(models.Model):
    enabled = models.BooleanField(default=False)
    limit = models.PositiveIntegerField(default=0)
    unlimited = models.BooleanField(default=False)

    class Meta:
        abstract = True

    def value(self):
        if self.entitlement.kind == FEATURE:
            return self.enabled
        return None if self.unlimited else self.limit


class TierEntitlement(EntitlementValue):
    tier = models.ForeignKey(Tier, on_delete=models.CASCADE, related_name='values')
    entitlement = models.ForeignKey(Entitlement, on_delete=models.PROTECT, related_name='tier_values')

    class Meta:
        unique_together = ('tier', 'entitlement')
        ordering = ('entitlement__group', 'entitlement__display_order')


class TenantSubscription(models.Model):
    MONTHLY, ANNUAL = 'monthly', 'annual'
    tenant = models.OneToOneField('multitenancy.Tenant', on_delete=models.CASCADE, related_name='subscription')
    tier = models.ForeignKey(Tier, on_delete=models.PROTECT, related_name='subscriptions')
    current_period_end = models.DateField()
    grace_until = models.DateField(null=True, blank=True)
    billing_cycle = models.CharField(max_length=10, choices=[(MONTHLY, _('Monthly')), (ANNUAL, _('Annual'))],
                                     default=MONTHLY, help_text=_('Informational only; nothing is billed.'))
    suspended_at = models.DateTimeField(null=True, blank=True)
    suspended_reason = models.TextField(blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        permissions = [('manage_subscriptions', 'Can manage tiers and subscriptions')]

    def __str__(self):
        return '{} → {}'.format(self.tenant.name, self.tier.name)

    def fill_grace_until(self):
        if self.grace_until is None:
            self.grace_until = self.current_period_end + datetime.timedelta(days=self.tier.grace_days)

    def save(self, *args, **kwargs):
        self.fill_grace_until()
        super().save(*args, **kwargs)


class TenantEntitlementOverride(EntitlementValue):
    tenant = models.ForeignKey('multitenancy.Tenant', on_delete=models.CASCADE, related_name='entitlement_overrides')
    entitlement = models.ForeignKey(Entitlement, on_delete=models.PROTECT, related_name='overrides')
    expires_at = models.DateField(null=True, blank=True)
    note = models.TextField()
    created_by_id = models.PositiveIntegerField(null=True, blank=True)
    created_by_label = models.CharField(max_length=150, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('tenant', 'entitlement')

    def is_live(self, today):
        return self.expires_at is None or self.expires_at >= today


class SubscriptionEvent(models.Model):
    ACTIONS = ['migrated', 'created', 'tier_changed', 'renewed', 'grace_extended', 'suspended', 'unsuspended',
               'override_set', 'override_removed', 'tier_edited', 'fallback_changed']
    # Kept when a tenant is deleted: no database constraint, no cascade.
    tenant = models.ForeignKey('multitenancy.Tenant', on_delete=models.DO_NOTHING, db_constraint=False,
                               related_name='subscription_events')
    action = models.CharField(max_length=30, choices=[(a, a) for a in ACTIONS])
    details = models.JSONField(default=dict, blank=True)
    actor_id = models.PositiveIntegerField(null=True, blank=True)
    actor_label = models.CharField(max_length=150, blank=True)
    note = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ('-created_at', '-id')

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValueError('Subscription events are append-only.')
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError('Subscription events are append-only.')


class SubscriptionSettings(models.Model):
    upgrade_url = models.URLField(blank=True, help_text=_('Where "Upgrade" buttons link to.'))
    alert_days_before_end = models.PositiveSmallIntegerField(default=7)

    class Meta:
        verbose_name_plural = 'subscription settings'

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)

    @classmethod
    def load(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


class EntitlementsVersion(models.Model):
    """Cache-validation tokens for resolved entitlements, read from the database by every server process.

    `scope` 0 covers every store (tiers and entitlements); any other value is one store's tenant pk (its
    subscription and overrides). A change replaces the token in the change's own transaction, so other processes
    see the new token only once the change commits, and a rolled-back change leaves the old token (and so every
    cache entry built from it) as it was. Tokens are random, never counters, so a rolled-back token never recurs.
    No foreign key: a row for a deleted store is harmless and a tenant delete must not depend on this table.
    """
    ALL_STORES = 0

    scope = models.PositiveBigIntegerField(primary_key=True)
    token = models.UUIDField()

    def __str__(self):
        return 'entitlements version {}'.format(self.scope)

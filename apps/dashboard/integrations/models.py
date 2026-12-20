from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils.translation import gettext_lazy as _

from apps.dashboard.integrations.constants import (CONSENT_CATEGORIES, DEFAULT_BANNER_TEXT, KIND_INLINE, KINDS,
                                                   NECESSARY, PLACEMENT_BODY_END, PLACEMENTS)


class Integration(models.Model):
    """One catalog provider for this store. `config` holds validated IDs only."""
    provider = models.CharField(max_length=40, unique=True)
    config = models.JSONField(default=dict, blank=True)
    enabled = models.BooleanField(default=False)
    version = models.PositiveIntegerField(default=1)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name='+')

    class Meta:
        permissions = [
            ('manage_integrations', _('Can manage storefront integrations and cookie consent')),
            ('manage_custom_scripts', _('Can manage custom storefront scripts')),
        ]


class CustomScript(models.Model):
    name = models.CharField(max_length=100)
    placement = models.CharField(max_length=10, choices=PLACEMENTS, default=PLACEMENT_BODY_END)
    kind = models.CharField(max_length=10, choices=KINDS, default=KIND_INLINE)
    code = models.TextField(blank=True)
    src_url = models.CharField(max_length=2048, blank=True)
    allowed_hosts = models.JSONField(default=list, blank=True)
    consent_category = models.CharField(max_length=10, choices=CONSENT_CATEGORIES, default=NECESSARY)
    enabled = models.BooleanField(default=False)
    display_order = models.PositiveIntegerField(default=0)
    version = models.PositiveIntegerField(default=1)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name='+')


class ConsentSettings(models.Model):
    """At most one row (pk=1)."""
    banner_enabled = models.BooleanField(default=True)
    banner_text = models.CharField(max_length=500, default=DEFAULT_BANNER_TEXT)
    privacy_url = models.CharField(max_length=2048, blank=True)
    consent_version = models.PositiveIntegerField(default=1)
    version = models.PositiveIntegerField(default=1)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name='+')

    class Meta:
        constraints = [models.CheckConstraint(condition=Q(pk=1), name='integrations_consent_singleton')]

    @classmethod
    def current(cls):
        """The saved row, or unsaved defaults. Never writes: the storefront calls this."""
        return cls.objects.filter(pk=1).first() or cls()


class IntegrationsState(models.Model):
    """At most one row (pk=1). `generation` goes up on every services write, in the write's own transaction.

    Each server process caches the storefront config with the generation it was built from and reuses it only
    while the generation is unchanged, so a write handled by one worker makes every other worker's copy stale.
    """
    generation = models.PositiveBigIntegerField(default=0)

    class Meta:
        constraints = [models.CheckConstraint(condition=Q(pk=1), name='integrations_state_singleton')]


class AppendOnlyError(Exception):
    pass


class AppendOnlyQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise AppendOnlyError('IntegrationEvent rows cannot be changed')

    def delete(self):
        raise AppendOnlyError('IntegrationEvent rows cannot be deleted')


class IntegrationEvent(models.Model):
    """Audit trail. Field names and hashes only: never code, URLs, IDs or shopper data."""
    action = models.CharField(max_length=40)
    object_type = models.CharField(max_length=20)
    object_id = models.CharField(max_length=40, blank=True)
    actor_user_id = models.PositiveIntegerField(null=True, blank=True)  # not a FK: survives user deletion
    details = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    objects = AppendOnlyQuerySet.as_manager()

    def save(self, *args, **kwargs):
        if not self._state.adding or self.pk is not None:
            raise AppendOnlyError('IntegrationEvent rows cannot be changed')
        kwargs['force_insert'] = True
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise AppendOnlyError('IntegrationEvent rows cannot be deleted')

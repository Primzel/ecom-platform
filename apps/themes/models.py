"""Theme registry. These tables live in the public schema (apps.themes is a shared app).

User ids are plain integers, not foreign keys: platform admins are public-schema users and tenant staff are
users of their own store schema, so no single user table can be referenced.
"""
from django.db import models
from django.utils.translation import gettext_lazy as _


class Theme(models.Model):
    TIER_PLATFORM = 'platform'
    TIER_PARTNER = 'partner'
    TIERS = ((TIER_PLATFORM, _('Platform')), (TIER_PARTNER, _('Partner')))

    name = models.SlugField(max_length=50, unique=True)
    display_name = models.CharField(max_length=100)
    tier = models.CharField(max_length=20, choices=TIERS)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ('name',)

    def __str__(self):
        return self.name


class ThemeVersion(models.Model):
    """One immutable, signed package. Rows are never deleted: revoking is a status change."""
    STATUS_INSTALLED = 'installed'
    STATUS_APPROVED = 'approved'
    STATUS_REVOKED = 'revoked'
    STATUSES = ((STATUS_INSTALLED, _('Installed')), (STATUS_APPROVED, _('Approved')), (STATUS_REVOKED, _('Revoked')))

    theme = models.ForeignKey(Theme, on_delete=models.PROTECT, related_name='versions')
    version = models.CharField(max_length=50)
    manifest = models.JSONField()
    sha256 = models.CharField(max_length=64)
    key_id = models.CharField(max_length=100)
    status = models.CharField(max_length=20, choices=STATUSES, default=STATUS_INSTALLED)
    installed_by_id = models.IntegerField(null=True, blank=True)
    installed_at = models.DateTimeField(auto_now_add=True)
    approved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ('theme__name', '-installed_at')
        constraints = [models.UniqueConstraint(fields=('theme', 'version'), name='themes_unique_theme_version')]

    def __str__(self):
        return f'{self.theme.name}@{self.version}'

    @property
    def is_approved(self):
        return self.status == self.STATUS_APPROVED


class TenantThemeAllowance(models.Model):
    """A theme a tenant's admins may choose from."""
    tenant = models.ForeignKey('multitenancy.Tenant', on_delete=models.CASCADE, related_name='theme_allowances')
    theme = models.ForeignKey(Theme, on_delete=models.PROTECT, related_name='allowances')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=('tenant', 'theme'), name='themes_unique_tenant_theme')]


class TenantThemePin(models.Model):
    """The exact theme version a tenant's storefront serves, plus the one before it for rollback."""
    tenant = models.OneToOneField('multitenancy.Tenant', on_delete=models.CASCADE, related_name='theme_pin')
    version = models.ForeignKey(ThemeVersion, on_delete=models.PROTECT, related_name='pins')
    previous_version = models.ForeignKey(ThemeVersion, on_delete=models.PROTECT, null=True, blank=True,
                                         related_name='previous_pins')
    changed_by_id = models.IntegerField(null=True, blank=True)
    changed_at = models.DateTimeField(auto_now=True)
    lock_version = models.PositiveIntegerField(default=1)

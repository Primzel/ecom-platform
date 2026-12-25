"""Theme registry. These tables live in the public schema (apps.themes is a shared app).

User ids are plain integers, not foreign keys: platform admins are public-schema users and tenant staff are
users of their own store schema, so no single user table can be referenced.
"""
import uuid

from django.db import models
from django.db.models import Q
from django.utils.text import slugify
from django.utils.translation import gettext_lazy as _


class ThemeQuerySet(models.QuerySet):
    def for_store(self, tenant):
        """Store-tier themes owned by `tenant`. The only way store-facing code may read store themes."""
        if tenant is None or getattr(tenant, 'pk', None) is None:
            return self.none()
        return self.filter(tier=Theme.TIER_STORE, owner_tenant_id=tenant.pk)


class ThemeVersionQuerySet(models.QuerySet):
    def for_store(self, tenant):
        if tenant is None or getattr(tenant, 'pk', None) is None:
            return self.none()
        return self.filter(theme__tier=Theme.TIER_STORE, theme__owner_tenant_id=tenant.pk)


class ThemeUploadJobQuerySet(models.QuerySet):
    def for_store(self, tenant):
        if tenant is None or getattr(tenant, 'pk', None) is None:
            return self.none()
        return self.filter(tenant_id=tenant.pk)


def store_theme_name(tenant, display_name):
    """Registry name for a store-uploaded theme: `s<tenant pk>-<slug>`, at most 50 characters (manifest.NAME_RE)."""
    prefix = f's{tenant.pk}-'
    slug = slugify(display_name or '', allow_unicode=False)[:50 - len(prefix)].strip('-_')
    return f'{prefix}{slug or "theme"}'


class Theme(models.Model):
    TIER_PLATFORM = 'platform'
    TIER_PARTNER = 'partner'
    TIER_STORE = 'store'
    TIERS = ((TIER_PLATFORM, _('Platform')), (TIER_PARTNER, _('Partner')), (TIER_STORE, _('Store')))

    name = models.SlugField(max_length=50, unique=True)
    display_name = models.CharField(max_length=100)
    tier = models.CharField(max_length=20, choices=TIERS)
    owner_tenant = models.ForeignKey('multitenancy.Tenant', null=True, blank=True, on_delete=models.PROTECT,
                                     related_name='owned_themes')
    created_at = models.DateTimeField(auto_now_add=True)

    objects = ThemeQuerySet.as_manager()

    class Meta:
        ordering = ('name',)
        constraints = [models.CheckConstraint(
            condition=Q(tier='store', owner_tenant__isnull=False) | (~Q(tier='store') & Q(owner_tenant__isnull=True)),
            name='themes_store_tier_has_owner')]

    def __str__(self):
        return self.name


class ThemeVersion(models.Model):
    """One immutable, signed package. Rows are never deleted: revoking is a status change."""
    STATUS_INSTALLED = 'installed'
    STATUS_APPROVED = 'approved'
    STATUS_REVOKED = 'revoked'
    STATUS_SUBMITTED = 'submitted'
    STATUS_REJECTED = 'rejected'
    STATUS_ARCHIVED = 'archived'
    STATUSES = ((STATUS_INSTALLED, _('Installed')), (STATUS_APPROVED, _('Approved')), (STATUS_REVOKED, _('Revoked')),
                (STATUS_SUBMITTED, _('Submitted')), (STATUS_REJECTED, _('Rejected')),
                (STATUS_ARCHIVED, _('Archived')))

    theme = models.ForeignKey(Theme, on_delete=models.PROTECT, related_name='versions')
    version = models.CharField(max_length=50)
    manifest = models.JSONField()
    sha256 = models.CharField(max_length=64)
    key_id = models.CharField(max_length=100)
    status = models.CharField(max_length=20, choices=STATUSES, default=STATUS_INSTALLED)
    installed_by_id = models.IntegerField(null=True, blank=True)
    installed_at = models.DateTimeField(auto_now_add=True)
    approved_at = models.DateTimeField(null=True, blank=True)
    submitted_at = models.DateTimeField(null=True, blank=True)
    reviewed_by_id = models.IntegerField(null=True, blank=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_note = models.TextField(blank=True, default='')
    review_report = models.JSONField(default=dict, blank=True)
    uploaded_by_id = models.IntegerField(null=True, blank=True)

    objects = ThemeVersionQuerySet.as_manager()

    class Meta:
        ordering = ('theme__name', '-installed_at')
        constraints = [models.UniqueConstraint(fields=('theme', 'version'), name='themes_unique_theme_version')]

    def __str__(self):
        return f'{self.theme.name}@{self.version}'

    @property
    def is_approved(self):
        return self.status == self.STATUS_APPROVED


class StoreThemeReview(ThemeVersion):
    """The platform review queue for store-uploaded versions (proxy: no table). Its own permission lets a platform
    reviewer approve or reject store themes without being a superuser."""

    class Meta:
        proxy = True
        verbose_name = _('store theme review')
        verbose_name_plural = _('store theme reviews')
        permissions = [('review_store_theme', 'Can review store themes')]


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


class ThemeUploadJob(models.Model):
    """One store upload moving through quarantine, scanning and validation. Scoped to the uploading store."""
    STATUS_QUEUED = 'queued'
    STATUS_PROCESSING = 'processing'
    STATUS_SUCCEEDED = 'succeeded'
    STATUS_FAILED = 'failed'
    STATUSES = ((STATUS_QUEUED, _('Queued')), (STATUS_PROCESSING, _('Processing')),
                (STATUS_SUCCEEDED, _('Succeeded')), (STATUS_FAILED, _('Failed')))

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey('multitenancy.Tenant', on_delete=models.PROTECT, related_name='theme_upload_jobs')
    theme = models.ForeignKey(Theme, null=True, blank=True, on_delete=models.PROTECT, related_name='upload_jobs')
    status = models.CharField(max_length=20, choices=STATUSES, default=STATUS_QUEUED)
    errors = models.JSONField(default=list, blank=True)
    uploaded_by_id = models.IntegerField(null=True, blank=True)
    quarantine_key = models.CharField(max_length=255, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    objects = ThemeUploadJobQuerySet.as_manager()

    class Meta:
        ordering = ('-created_at',)

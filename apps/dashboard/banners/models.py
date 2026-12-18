import os
import uuid

from colorfield.fields import ColorField
from django.core.exceptions import ValidationError
from django.db import connection, models
from django.urls import reverse
from django.utils.translation import gettext_lazy as _
from oscar.models.fields import AutoSlugField

from apps.dashboard.configurable_menu.links import LinkTargetMixin

IMAGE_EXTENSIONS = {'.jpg', '.jpeg', '.png', '.webp'}


def get_tenant_specific_upload_folder(instance, filename):
    """Old upload path. Kept only because migration 0001 refers to it."""
    return 'banners/{0}/{1}'.format(connection.tenant.name, filename)


def banner_image_upload_to(instance, filename):
    """banners/<schema>/<random>.<ext>: per-store folder, no collisions, no original file names."""
    extension = os.path.splitext(filename)[1].lower()
    if extension not in IMAGE_EXTENSIONS:
        extension = ''
    return 'banners/{}/{}{}'.format(connection.schema_name, uuid.uuid4().hex, extension)


class Banner(models.Model):
    title = models.CharField(verbose_name='Banner Title', max_length=255)
    # Set once from the title; themes look banners up by it, so it never changes.
    slug = AutoSlugField(_('Slug'), max_length=128, unique=True, populate_from='title')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.title

    def get_absolute_url(self):
        return reverse('dashboard:dashboard_banners:banner-editor', args=(self.pk,))

    @property
    def version(self):
        """Opaque token the editor sends back to detect concurrent changes."""
        return self.updated_at.isoformat()

    def touch(self):
        self.save(update_fields=['updated_at'])


class BannerImage(LinkTargetMixin, models.Model):
    """One slide of a banner."""
    STATUS_NO_IMAGE, STATUS_HIDDEN, STATUS_SCHEDULED, STATUS_ENDED, STATUS_LIVE = (
        'no_image', 'hidden', 'scheduled', 'ended', 'live')
    link_required = False

    banner = models.ForeignKey(Banner, on_delete=models.CASCADE, related_name='images')
    image = models.ImageField(_('Desktop image'), upload_to=banner_image_upload_to, blank=True,
                              max_length=255)
    mobile_image = models.ImageField(_('Mobile image'), upload_to=banner_image_upload_to, blank=True,
                              max_length=255)
    alt_text = models.CharField(_('Alt text'), max_length=255, blank=True)
    heading = models.CharField(_('Heading'), max_length=120, blank=True)
    subheading = models.CharField(_('Subheading'), max_length=255, blank=True)
    button_text = models.CharField(_('Button text'), max_length=40, blank=True)
    link_type = models.CharField(_('Links to'), max_length=16, choices=LinkTargetMixin.LINK_TYPE_CHOICES,
                                 blank=True, default='')
    color = ColorField(format='hex')
    text_color = ColorField(_('Text colour'), default='#222222')
    position = models.PositiveIntegerField(_('Position'), default=0)
    is_visible = models.BooleanField(_('Visible'), default=True)
    starts_at = models.DateTimeField(_('Show from'), null=True, blank=True)
    ends_at = models.DateTimeField(_('Show until'), null=True, blank=True)
    # The free-form HTML from before the editor. Read-only, never rendered.
    legacy_content = models.TextField(_('Original content'), blank=True)

    class Meta:
        ordering = ['position', 'id']

    def __str__(self):
        return self.heading or self.banner.title

    def clean(self):
        super().clean()
        errors = {}
        if self.button_text and not self.link_type:
            errors['link_type'] = [_('Choose where the button links to.')]
        if self.link_type and not self.button_text:
            errors['button_text'] = [_('Enter the button text, or choose "No button".')]
        if self.starts_at and self.ends_at and self.ends_at <= self.starts_at:
            errors['ends_at'] = [_('The end must be after the start.')]
        if errors:
            raise ValidationError(errors)

    def status(self, at):
        if not self.image:
            return self.STATUS_NO_IMAGE
        if not self.is_visible:
            return self.STATUS_HIDDEN
        if self.starts_at and at < self.starts_at:
            return self.STATUS_SCHEDULED
        if self.ends_at and at >= self.ends_at:
            return self.STATUS_ENDED
        return self.STATUS_LIVE

    def is_live(self, at):
        return self.status(at) == self.STATUS_LIVE

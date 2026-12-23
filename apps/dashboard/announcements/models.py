"""The storefront announcement bar: a few short messages that rotate in the theme's top bar.

Each store (schema) has at most one AnnouncementBar row, always pk=1 (database constraint), and up to
MAX_MESSAGES messages on it.
"""
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q
from django.utils.translation import gettext_lazy as _

from apps.dashboard.configurable_menu.links import LinkTargetMixin

BAR_PK = 1
MAX_MESSAGES = 10
MAX_TEXT_LENGTH = 120
INTERVAL_MIN, INTERVAL_MAX, DEFAULT_INTERVAL = 3, 15, 5


class AnnouncementBar(models.Model):
    STYLE_DARK, STYLE_LIGHT, STYLE_BRAND = 'dark', 'light', 'brand'
    STYLE_CHOICES = (
        (STYLE_DARK, _('Dark')),
        (STYLE_LIGHT, _('Light')),
        (STYLE_BRAND, _('Brand colour')),
    )

    show_messages = models.BooleanField(_('Show messages'), default=True)
    autoplay = models.BooleanField(_('Rotate automatically'), default=True)
    interval_seconds = models.PositiveSmallIntegerField(
        _('Seconds per message'), default=DEFAULT_INTERVAL,
        validators=[MinValueValidator(INTERVAL_MIN), MaxValueValidator(INTERVAL_MAX)])
    style = models.CharField(_('Style'), max_length=16, choices=STYLE_CHOICES, default=STYLE_DARK)
    # Set when the messages were copied from the theme's old hardcoded text; cleared by the first save.
    needs_review = models.BooleanField(default=False)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.CheckConstraint(condition=Q(pk=BAR_PK), name='announcement_bar_single_row')]

    def __str__(self):
        return str(_('Announcement bar'))

    @property
    def version(self):
        """Opaque token the editor sends back to detect concurrent changes."""
        return self.updated_at.isoformat()

    @classmethod
    def current(cls):
        """The store's bar, or None when it has never been saved."""
        return cls.objects.filter(pk=BAR_PK).first()


class AnnouncementMessage(LinkTargetMixin, models.Model):
    STATUS_HIDDEN, STATUS_SCHEDULED, STATUS_ENDED, STATUS_LIVE = 'hidden', 'scheduled', 'ended', 'live'
    link_required = False

    bar = models.ForeignKey(AnnouncementBar, on_delete=models.CASCADE, related_name='messages')
    text = models.CharField(_('Text'), max_length=MAX_TEXT_LENGTH)
    link_type = models.CharField(_('Links to'), max_length=16, choices=LinkTargetMixin.LINK_TYPE_CHOICES,
                                 blank=True, default='')
    is_visible = models.BooleanField(_('Visible'), default=True)
    starts_at = models.DateTimeField(_('Show from'), null=True, blank=True)
    ends_at = models.DateTimeField(_('Show until'), null=True, blank=True)
    position = models.PositiveIntegerField(_('Position'), default=0)

    class Meta:
        ordering = ['position', 'id']

    def __str__(self):
        return self.text

    def clean(self):
        super().clean()
        if self.starts_at and self.ends_at and self.ends_at <= self.starts_at:
            raise ValidationError({'ends_at': [_('The end must be after the start.')]})

    def status(self, at):
        if not self.is_visible:
            return self.STATUS_HIDDEN
        if self.starts_at and at < self.starts_at:
            return self.STATUS_SCHEDULED
        if self.ends_at and at >= self.ends_at:
            return self.STATUS_ENDED
        return self.STATUS_LIVE

    def is_live(self, at):
        return self.status(at) == self.STATUS_LIVE

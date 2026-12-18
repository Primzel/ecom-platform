from urllib.parse import urlparse

from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.db.models import Q
from django.urls import reverse
from django.utils.translation import gettext_lazy as _
from oscar.apps.catalogue.abstract_models import AbstractCategory

URL_ERROR = _('Enter a URL starting with https://, http:// or /.')


def validate_menu_url(value):
    """Allow http(s) URLs with a host, or site paths. Blocks javascript:, data:, //host and similar."""
    if (not value or value != value.strip() or '\\' in value
            or any(ord(char) < 32 or ord(char) == 127 for char in value)):
        raise ValidationError(URL_ERROR, code='invalid_url')
    if value.startswith('/'):
        if value.startswith('//'):
            raise ValidationError(URL_ERROR, code='invalid_url')
        return
    parsed = urlparse(value)
    if parsed.scheme.lower() in ('http', 'https') and parsed.netloc:
        return
    raise ValidationError(URL_ERROR, code='invalid_url')


class PartnerConfigurableMenu(models.Model):
    title = models.CharField(max_length=250)
    is_primary = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['is_primary'], condition=Q(is_primary=True),
                                               name='configurable_menu_single_primary')]

    def __str__(self):
        return "{title}{status}".format(title=self.title, status=' (primary)' if self.is_primary else '')

    def get_absolute_url(self):
        return reverse('dashboard:configurable_menu:menu-editor', args=(self.pk,))

    @property
    def version(self):
        """Opaque token the editor sends back to detect concurrent changes."""
        return self.updated_at.isoformat()

    def touch(self):
        self.save(update_fields=['updated_at'])

    def make_primary(self):
        with transaction.atomic():
            # Unset the others first: the database allows only one primary menu.
            type(self).objects.filter(is_primary=True).exclude(pk=self.pk).update(is_primary=False)
            self.is_primary = True
            self.save(update_fields=['is_primary', 'updated_at'])


class PartnerConfigurableMenuItem(AbstractCategory):
    LINK_CATEGORY, LINK_PRODUCT, LINK_PAGE, LINK_URL = 'category', 'product', 'page', 'url'
    LINK_TYPE_CHOICES = (
        (LINK_CATEGORY, _('Category')),
        (LINK_PRODUCT, _('Product')),
        (LINK_PAGE, _('Page')),
        (LINK_URL, _('URL')),
    )
    TARGET_FIELDS = {
        LINK_CATEGORY: 'link_category',
        LINK_PRODUCT: 'link_product',
        LINK_PAGE: 'link_page',
        LINK_URL: 'link_url',
    }
    MAX_DEPTH = 3

    # Legacy fields: no longer used; removal is a separate, confirmed follow-up.
    category = models.ManyToManyField(
        'catalogue.Category', related_name="partner_menu_items",
        blank=True, verbose_name=_("Categories"))
    patner_menu = models.ForeignKey('PartnerConfigurableMenu', related_name='menu', on_delete=models.CASCADE)
    included_categories = models.ManyToManyField(
        'catalogue.Category', related_name='menu_includes', blank=True,
        verbose_name=_("Included Categories"))

    link_type = models.CharField(_('Links to'), max_length=16, choices=LINK_TYPE_CHOICES, default=LINK_CATEGORY)
    link_category = models.ForeignKey('catalogue.Category', null=True, blank=True, on_delete=models.SET_NULL,
                                      related_name='+', verbose_name=_('Category'))
    link_product = models.ForeignKey('catalogue.Product', null=True, blank=True, on_delete=models.SET_NULL,
                                     related_name='+', verbose_name=_('Product'))
    link_page = models.ForeignKey('flatpages.FlatPage', null=True, blank=True, on_delete=models.SET_NULL,
                                  related_name='+', verbose_name=_('Page'))
    link_url = models.CharField(_('URL'), max_length=500, blank=True, validators=[validate_menu_url])
    open_in_new_tab = models.BooleanField(_('Open in new tab'), default=False)

    class Meta:
        abstract = False
        app_label = 'configurable_menu'
        ordering = ['path']
        verbose_name = _("Configurable MenuItem")
        verbose_name_plural = _("Configurable MenuItems")

    def clean(self):
        super().clean()
        field = self.TARGET_FIELDS.get(self.link_type)
        if field is None:
            raise ValidationError({'link_type': _('Choose what this item links to.')})
        value = self.link_url if field == 'link_url' else getattr(self, field + '_id')
        if not value:
            raise ValidationError({field: _('This field is required.')})

    def save(self, *args, **kwargs):
        # Keep only the target of the current link type.
        for link_type, field in self.TARGET_FIELDS.items():
            if link_type != self.link_type:
                setattr(self, field, '' if field == 'link_url' else None)
        super().save(*args, **kwargs)

    def get_link_target(self):
        field = self.TARGET_FIELDS.get(self.link_type)
        return getattr(self, field) if field else None

    def get_link_url(self):
        """The URL customers should go to, or None when the target is missing, hidden or unsafe."""
        if self.link_type == self.LINK_URL:
            try:
                validate_menu_url(self.link_url)
            except ValidationError:
                return None
            return self.link_url
        target = self.get_link_target()
        if target is None:
            return None
        if self.link_type == self.LINK_CATEGORY and not (target.is_public and target.ancestors_are_public):
            return None
        if self.link_type == self.LINK_PRODUCT and not target.is_public:
            return None
        return target.get_absolute_url()

    def get_target_label(self):
        if self.link_type == self.LINK_URL:
            return self.link_url
        target = self.get_link_target()
        if target is None:
            return ''
        if self.link_type == self.LINK_CATEGORY:
            return target.full_name
        if self.link_type == self.LINK_PRODUCT:
            return target.get_title()
        return target.title

"""Link fields shared by menu items and banner slides: a category, product, flat page or URL."""
from urllib.parse import urlparse

from django.core.exceptions import ValidationError
from django.db import models
from django.utils.translation import gettext_lazy as _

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


class LinkTargetMixin(models.Model):
    """Where something links to. Exactly one target field is used, chosen by `link_type`.

    Set `link_required = False` (and override `link_type` with blank=True, default='') to allow no link.
    """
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
    link_required = True

    link_type = models.CharField(_('Links to'), max_length=16, choices=LINK_TYPE_CHOICES, default=LINK_CATEGORY)
    link_category = models.ForeignKey('catalogue.Category', null=True, blank=True, on_delete=models.SET_NULL,
                                      related_name='+', verbose_name=_('Category'))
    link_product = models.ForeignKey('catalogue.Product', null=True, blank=True, on_delete=models.SET_NULL,
                                     related_name='+', verbose_name=_('Product'))
    link_page = models.ForeignKey('flatpages.FlatPage', null=True, blank=True, on_delete=models.SET_NULL,
                                  related_name='+', verbose_name=_('Page'))
    link_url = models.CharField(_('URL'), max_length=500, blank=True, validators=[validate_menu_url])

    class Meta:
        abstract = True

    def clean(self):
        super().clean()
        if not self.link_type and not self.link_required:
            return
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
        """The URL customers should go to, or None when there is no link or the target is missing,
        hidden or unsafe."""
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

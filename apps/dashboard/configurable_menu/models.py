from django.db import models, transaction
from django.db.models import Q
from django.urls import reverse
from django.utils.translation import gettext_lazy as _
from oscar.apps.catalogue.abstract_models import AbstractCategory

# validate_menu_url and URL_ERROR stay importable from here: migration 0009 refers to
# apps.dashboard.configurable_menu.models.validate_menu_url.
from apps.dashboard.configurable_menu.links import URL_ERROR, LinkTargetMixin, validate_menu_url  # noqa: F401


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


class PartnerConfigurableMenuItem(LinkTargetMixin, AbstractCategory):
    MAX_DEPTH = 3

    # Legacy fields: no longer used; removal is a separate, confirmed follow-up.
    category = models.ManyToManyField(
        'catalogue.Category', related_name="partner_menu_items",
        blank=True, verbose_name=_("Categories"))
    patner_menu = models.ForeignKey('PartnerConfigurableMenu', related_name='menu', on_delete=models.CASCADE)
    included_categories = models.ManyToManyField(
        'catalogue.Category', related_name='menu_includes', blank=True,
        verbose_name=_("Included Categories"))

    open_in_new_tab = models.BooleanField(_('Open in new tab'), default=False)

    def generate_slug(self):
        """Oscar's slug, cut to fit the column: transliterating non-Latin labels can make it much longer than
        the label (100 CJK characters give 500), which would fail to save. Slugs are not unique, so cutting is safe."""
        max_length = self._meta.get_field('slug').max_length
        return super().generate_slug()[:max_length].rstrip('-')

    class Meta:
        abstract = False
        app_label = 'configurable_menu'
        ordering = ['path']
        verbose_name = _("Configurable MenuItem")
        verbose_name_plural = _("Configurable MenuItems")

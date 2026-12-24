from oscar.apps.catalogue.abstract_models import AbstractCategory, AbstractProduct
from oscar.core.utils import slugify

from apps.catalogue.slugs import FittedSlugMixin, fit_slug


class Category(FittedSlugMixin, AbstractCategory):
    """Oscar's Category, with slugs that always fit their column. Same table and fields as Oscar's."""


class Product(AbstractProduct):
    """Oscar's Product, with a generated slug that always fits its column (#78). Same table and fields as Oscar's."""

    def save(self, *args, **kwargs):
        if not self.slug:
            # Oscar's save() would set slugify(get_title()) uncut; set the cut slug first so its branch is skipped.
            self.slug = fit_slug(type(self), slugify(self.get_title()))
        return super().save(*args, **kwargs)


from oscar.apps.catalogue.models import *  # noqa isort:skip

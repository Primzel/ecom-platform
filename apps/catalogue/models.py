from oscar.apps.catalogue.abstract_models import AbstractCategory

from apps.catalogue.slugs import FittedSlugMixin


class Category(FittedSlugMixin, AbstractCategory):
    """Oscar's Category, with slugs that always fit their column. Same table and fields as Oscar's."""


from oscar.apps.catalogue.models import *  # noqa isort:skip

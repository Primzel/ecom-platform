"""Generated slugs cut to fit their column, for categories, navigation menu items and products.

Oscar transliterates names and titles into slugs, and non-Latin text grows (100 CJK characters give a
500-character slug), so a valid name could fail to save. These slugs are not unique (URLs carry the pk),
so cutting them is safe.
"""


def fit_slug(model_cls, value):
    """``value`` cut to ``model_cls``'s slug column, without a trailing ``-``."""
    max_length = model_cls._meta.get_field('slug').max_length
    return value[:max_length].rstrip('-')


class FittedSlugMixin:
    """Oscar's generated slug (AbstractCategory.generate_slug), cut to fit the slug column."""

    def generate_slug(self):
        return fit_slug(type(self), super().generate_slug())

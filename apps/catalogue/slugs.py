"""Slug helpers for models built on Oscar's AbstractCategory (shop categories and navigation menu items)."""


class FittedSlugMixin:
    """Oscar's generated slug, cut to fit the slug column.

    Oscar transliterates the name into the slug, and non-Latin text grows (100 CJK characters give a
    500-character slug), so a valid name could fail to save. These slugs are not unique (URLs carry the pk),
    so cutting them is safe.
    """

    def generate_slug(self):
        max_length = self._meta.get_field('slug').max_length
        return super().generate_slug()[:max_length].rstrip('-')

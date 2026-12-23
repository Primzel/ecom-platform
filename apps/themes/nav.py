"""Dashboard menu access for the theme chooser. Imported from settings, so it must not import models."""


def staff_only(user, url_name=None, url_args=None, url_kwargs=None):
    return bool(user and user.is_authenticated and user.is_active and user.is_staff)

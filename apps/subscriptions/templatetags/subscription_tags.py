from django import template

register = template.Library()


@register.simple_tag
def subscriptions_attention(request):
    """Stores that need attention, for platform admins on the public schema only; otherwise nothing."""
    from apps.subscriptions.admin import can_manage
    from apps.subscriptions.services import needs_attention
    if not can_manage(request):
        return []
    return needs_attention()

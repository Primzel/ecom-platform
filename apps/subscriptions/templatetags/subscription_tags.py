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


@register.filter
def feature_locked(url, request):
    from apps.subscriptions.paths import feature_for_path
    entitlements = getattr(request, 'entitlements', None)
    user = getattr(request, 'user', None)
    if entitlements is None or not url or not (user and user.is_authenticated and user.is_staff):
        return False
    key = feature_for_path(url)
    return bool(key) and not entitlements.has_feature(key)


@register.filter
def has_entitlement(request, key):
    """Deny by default: with no tier context (public schema, or a page rendered without TierMiddleware) the
    store is not entitled."""
    entitlements = getattr(request, 'entitlements', None)
    return entitlements is not None and entitlements.has_feature(key)


@register.inclusion_tag('subscriptions/banner.html', takes_context=True)
def plan_banner(context):
    from apps.subscriptions.usage import banner_for
    request = context.get('request')
    entitlements = getattr(request, 'entitlements', None)
    if entitlements is None or not (request.user.is_authenticated and request.user.is_staff):
        return {'banner': None}
    return {'banner': banner_for(request.tenant, entitlements)}

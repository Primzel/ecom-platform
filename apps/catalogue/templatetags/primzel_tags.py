from django import template
from django.db.models import Prefetch
from oscar.core.loading import get_class, get_model
from oscar.templatetags.currency_filters import currency as currency_filter

ProductAttributeValue = get_model('catalogue', 'ProductAttributeValue')
Selector = get_class('partner.strategy', 'Selector')

register = template.Library()


@register.simple_tag(takes_context=True)
def product_options(context, product):
    options = dict([(op.name.lower(), set()) for op in product.options.all()])
    for child_product in product.children.all():
        for child_product_option in child_product.attribute_values.all():
            option_group_name = child_product_option.value_option.group.name.lower()
            if option_group_name in options:
                options[option_group_name.lower()].add(child_product_option.value_option.option)
    return options


def _strategy(context):
    request = context.get('request')
    strategy = getattr(request, 'strategy', None)
    return strategy or Selector().strategy(request=request, user=getattr(request, 'user', None))


def get_variant_info(product, strategy):
    """
    Variant data for a parent product's card or form, limited to children that
    can be bought:

    - ``descriptors``: ``[(attribute name, [(value, [child ids])])]``. Attribute
      names are sorted; values keep the children's order.
    - ``variants``: ``{child id (str): {'price': formatted price, 'available': True}}``,
      for the client script.
    - ``price_range``: ``{'min', 'max', 'currency'}``, or ``None`` when nothing
      can be bought.
    - ``any_available``: whether any child can be bought.

    The number of queries doesn't depend on how many children there are.
    """
    if not product.is_parent:
        return {'descriptors': [], 'variants': {}, 'price_range': None, 'any_available': False}

    children = product.children.filter(is_public=True).order_by('pk').prefetch_related(
        'stockrecords',
        Prefetch('attribute_values',
                 queryset=ProductAttributeValue.objects.select_related('attribute', 'value_option')),
    )

    descriptors, variants, prices, currency = {}, {}, [], None
    for child in children:
        # Availability reads the product class through child.parent; reuse the loaded parent.
        child.parent = product
        info = strategy.fetch_for_product(child)
        if not (info.availability.is_available_to_buy and info.price.exists):
            continue
        price = info.price.excl_tax
        currency = currency or info.price.currency
        prices.append(price)
        variants[str(child.pk)] = {'price': currency_filter(price, info.price.currency), 'available': True}
        for attribute_value in child.attribute_values.all():
            ids = descriptors.setdefault(attribute_value.attribute.name, {}).setdefault(
                str(attribute_value.value), [])
            ids.append(child.pk)

    return {
        'descriptors': sorted((name, list(values.items())) for name, values in descriptors.items()),
        'variants': variants,
        'price_range': {'min': min(prices), 'max': max(prices), 'currency': currency} if prices else None,
        'any_available': bool(variants),
    }


@register.simple_tag(takes_context=True)
def variant_info(context, product):
    """``{% variant_info product as info %}``: see ``get_variant_info``."""
    return get_variant_info(product, _strategy(context))


@register.inclusion_tag('oscar/catalogue/partials/variant_descriptors.html', takes_context=True)
def render_variant_descriptors(context, product, id_prefix='variant', info=None):
    """
    Variant pickers for a parent product. ``id_prefix`` keeps DOM ids unique
    when the same product appears more than once on a page (a card and its
    quick view).
    """
    if info is None:
        info = get_variant_info(product, _strategy(context))
    return {
        'product': product,
        'id_prefix': id_prefix,
        'descriptors': info['descriptors'],
    }


@register.filter
def count_high_reviews(reviews, rating_threshold=3):
    return reviews.filter(score__gte=rating_threshold).count()


@register.filter
def review_percentage_five_star(reviews):
    total_count = reviews.count()
    if not total_count:
        return 0
    return round((reviews.filter(score=5).count() / total_count) * 100)


@register.filter
def review_count_five_star(reviews):
    return reviews.filter(score=5).count()


@register.filter
def review_percentage_four_star(reviews):
    total_count = reviews.count()
    if not total_count:
        return 0
    return round((reviews.filter(score=4).count() / total_count) * 100)


@register.filter
def review_count_four_star(reviews):
    return reviews.filter(score=4).count()


@register.filter
def review_percentage_three_star(reviews):
    total_count = reviews.count()
    if not total_count:
        return 0
    return round((reviews.filter(score=3).count() / total_count) * 100)


@register.filter
def review_count_three_star(reviews):
    return reviews.filter(score=3).count()


@register.filter
def review_percentage_two_star(reviews):
    total_count = reviews.count()
    if not total_count:
        return 0
    return round((reviews.filter(score=2).count() / total_count) * 100)


@register.filter
def review_count_two_star(reviews):
    return reviews.filter(score=2).count()


@register.filter
def review_percentage_one_star(reviews):
    total_count = reviews.count()
    if not total_count:
        return 0
    return round((reviews.filter(score=1).count() / total_count) * 100)


@register.filter
def review_count_one_star(reviews):
    return reviews.filter(score=1).count()

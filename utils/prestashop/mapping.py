"""Pure functions that turn PrestaShop webservice payloads into Oscar-friendly records."""
from decimal import Decimal, InvalidOperation

# Oscar's create_from_breadcrumbs splits category paths on this separator.
BREADCRUMB_SEPARATOR = ' > '


def lang_value(value, language_id):
    """Return the text of a PrestaShop multi-language field for ``language_id``.

    Webservice fields come as ``[{"id": "1", "value": "..."}, ...]`` (``language_id`` is the
    language id); Admin API fields come keyed by locale, ``{"en-US": "..."}`` (``language_id``
    is the locale). Plain strings are returned as-is. Falls back to the first language when
    the requested one is missing.
    """
    if value is None:
        return ''
    if isinstance(value, str):
        return value
    if not value:
        return ''
    if isinstance(value, dict):
        if language_id in value:
            return value[language_id] or ''
        return next(iter(value.values())) or ''
    for entry in value:
        if str(entry.get('id')) == str(language_id):
            return entry.get('value') or ''
    return value[0].get('value') or ''


def _int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _flag(value):
    return str(value) == '1'


def _category_name(category, language_id):
    # The breadcrumb separator inside a name would create a bogus sub-category.
    return lang_value(category.get('name'), language_id).replace('>', '-').strip()


def build_category_paths(categories, language_id):
    """Map PrestaShop category id -> Oscar breadcrumb path ("Parent > Child").

    PrestaShop's technical "Root" (id_parent 0) and the shop root ("Home",
    is_root_category=1) are not real catalogue categories and are left out.
    """
    by_id = {_int(c['id']): c for c in categories}
    skipped = {cid for cid, c in by_id.items() if _int(c.get('id_parent')) == 0 or _flag(c.get('is_root_category'))}

    paths = {}

    def path_for(category_id, seen=()):
        if category_id in paths:
            return paths[category_id]
        category = by_id[category_id]
        parent_id = _int(category.get('id_parent'))
        name = _category_name(category, language_id)
        if parent_id in by_id and parent_id not in skipped and parent_id not in seen:
            path = path_for(parent_id, seen + (category_id,)) + BREADCRUMB_SEPARATOR + name
        else:
            path = name
        paths[category_id] = path
        return path

    for category_id in by_id:
        if category_id not in skipped:
            path_for(category_id)
    return paths


def _price(value):
    try:
        return Decimal(str(value)).quantize(Decimal('0.01'))
    except (InvalidOperation, TypeError):
        return None


def to_product_record(product, category_paths, stock, language_id):
    """Map a PrestaShop product (``display=full``) to the fields the importer writes."""
    product_id = _int(product['id'])
    associations = product.get('associations') or {}

    categories = []
    for category in associations.get('categories') or []:
        path = category_paths.get(_int(category.get('id')))
        if path and path not in categories:
            categories.append(path)

    description = lang_value(product.get('description'), language_id) or \
        lang_value(product.get('description_short'), language_id)

    return {
        'prestashop_id': product_id,
        # Reference is the merchant SKU; fall back to a stable id so re-runs update, not duplicate.
        'upc': (product.get('reference') or '').strip() or 'PS-{}'.format(product_id),
        'title': lang_value(product.get('name'), language_id).strip(),
        'description': description,
        'slug': lang_value(product.get('link_rewrite'), language_id).strip(),
        'price': _price(product.get('price')),
        'num_in_stock': max(_int(stock.get(product_id)), 0),
        'is_public': _flag(product.get('active')),
        'requires_shipping': not _flag(product.get('is_virtual')),
        'categories': sorted(categories),
        'image_ids': [str(image['id']) for image in associations.get('images') or []],
    }


def admin_categories_as_webservice(categories, locale):
    """Turn Admin API category details into the shape ``build_category_paths`` expects.

    The Admin API has no ``is_root_category`` flag: a category whose parent is the technical
    root (parent 0) is a shop root ("Home") and is skipped like on the Webservice. The technical
    root may be missing (some shops fail to return it); PrestaShop gives it id 1, so a category
    whose parent is a missing id 1 is also treated as a shop root.
    """
    parents = {_int(c['categoryId']): _int(c.get('parentCategoryId')) for c in categories}
    converted = []
    for category in categories:
        parent_id = _int(category.get('parentCategoryId'))
        is_shop_root = parents.get(parent_id) == 0 or (parent_id == 1 and parent_id not in parents)
        converted.append({
            'id': _int(category['categoryId']),
            'id_parent': str(parent_id),
            'is_root_category': '1' if is_shop_root else '0',
            'name': lang_value(category.get('names'), locale),
        })
    return converted


def admin_product_record(product, category_paths, locale, image_urls):
    """Map an Admin API product detail (``GET /admin-api/products/{id}``) to an importer record."""
    product_id = _int(product['productId'])
    categories = []
    for category in product.get('categories') or []:
        path = category_paths.get(_int(category.get('categoryId')))
        if path and path not in categories:
            categories.append(path)

    return {
        'prestashop_id': product_id,
        'upc': (product.get('reference') or '').strip() or 'PS-{}'.format(product_id),
        'title': lang_value(product.get('names'), locale).strip(),
        'description': lang_value(product.get('descriptions'), locale) or
        lang_value(product.get('shortDescriptions'), locale),
        'slug': lang_value(product.get('linkRewrites'), locale).strip(),
        'price': _price(product.get('priceTaxExcluded')),
        'num_in_stock': max(_int(product.get('quantity')), 0),
        'is_public': bool(product.get('enabled')),
        'requires_shipping': product.get('type') != 'virtual',
        'categories': sorted(categories),
        'image_ids': list(image_urls),
    }


def stock_by_product(stock_availables):
    """Map product id -> quantity, using the product-level row (id_product_attribute 0)."""
    stock = {}
    for row in stock_availables:
        if _int(row.get('id_product_attribute')) == 0:
            stock[_int(row.get('id_product'))] = _int(row.get('quantity'))
    return stock

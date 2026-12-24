"""
Declarative test data for the sandbox seeder. Every name, code and value is obviously fake.

A scenario marked ``minimal: True`` is seeded by both profiles; the rest only by ``--profile full``.
Adding a variation means adding a row here, not new seeder code.
"""
from decimal import Decimal as D

PARTNER = 'ACME-TEST Partner'
PARTNER_B = 'ACME-TEST Partner B'
PARTNERS = (PARTNER, PARTNER_B)

OPTION_GROUPS = {
    'acme-test-colors': ('ACME-TEST Colors', ['red', 'blue', 'green', 'black']),
    'acme-test-sizes': ('ACME-TEST Sizes', ['S', 'M', 'L', 'XL']),
}

# Product classes. ``attributes``: (code, name, type, required, option_group_code).
# The Kitchen Sink class gets one attribute of every type Oscar defines (added by the seeder, so a type
# added by an Oscar upgrade is covered without editing this table).
PRODUCT_CLASSES = {
    'apparel': {'name': 'ACME-TEST Apparel', 'requires_shipping': True, 'track_stock': True, 'minimal': True,
                'attributes': [('color', 'Color', 'text', False, None), ('size', 'Size', 'text', False, None)]},
    'grocery': {'name': 'ACME-TEST Grocery', 'requires_shipping': True, 'track_stock': True, 'minimal': True,
                'attributes': [('weight', 'Weight (kg)', 'float', False, None)]},
    'digital': {'name': 'ACME-TEST Digital', 'requires_shipping': False, 'track_stock': False,
                'attributes': [('licence', 'Licence', 'text', False, None)]},
    'service': {'name': 'ACME-TEST Service', 'requires_shipping': False, 'track_stock': False, 'attributes': []},
    'kitchen_sink': {'name': 'ACME-TEST Kitchen Sink', 'requires_shipping': True, 'track_stock': True,
                     'attributes': [], 'all_attribute_types': True},
}

# Customer-input options. One of every Option type is added by the seeder; these two are the
# required/optional text pair the add-to-basket form must handle.
OPTIONS = [
    ('acme-test-engraving', 'ACME-TEST Engraving', 'text', False),
    ('acme-test-gift-note', 'ACME-TEST Gift note (required)', 'text', True),
]

# Category breadcrumbs. ``is_public: False`` hides the last category.
CATEGORIES = [
    {'path': ['ACME-TEST Root', 'Clothing', 'Hoodies'], 'minimal': True},
    {'path': ['ACME-TEST Root', 'Clothing', 'T-Shirts']},
    {'path': ['ACME-TEST Root', 'Grocery', 'Eggs'], 'minimal': True},
    {'path': ['ACME-TEST Root', 'Digital']},
    {'path': ['ACME-TEST Root', 'Empty category']},
    {'path': ['ACME-TEST Root', 'Hidden category'], 'is_public': False},
]

LONG_TEXT = ('ACME-TEST long title with unicode — café, naïve, 日本語, العربية (RTL) and an emoji 🥚 '
             'to check wrapping, truncation and escaping ') * 3
XSS_TEXT = 'ACME-TEST <script>alert("xss")</script><img src=x onerror=alert(1)> "quoted" & \'single\''

# Stock records: (partner, price, num_in_stock, num_allocated, low_stock_threshold).
def stock(price, num_in_stock=50, allocated=0, threshold=None, partner=PARTNER):
    return {'partner': partner, 'price': None if price is None else D(price), 'num_in_stock': num_in_stock,
            'num_allocated': allocated, 'low_stock_threshold': threshold}


# Standalone products. ``images``: how many generated images; ``stock``: list of stock records (empty = none).
STANDALONE = [
    {'upc': 'ACME-TEST-STD-001', 'title': 'ACME-TEST Standard product', 'class': 'grocery', 'images': 1,
     'category': 'Eggs', 'stock': [stock('9.99')], 'minimal': True, 'purpose': 'Happy path: in stock, one image'},
    {'upc': 'ACME-TEST-STD-NOIMG', 'title': 'ACME-TEST No image', 'class': 'grocery', 'images': 0,
     'category': 'Eggs', 'stock': [stock('4.50')], 'minimal': True,
     'purpose': 'Fallback image on card, quick view and gallery'},
    {'upc': 'ACME-TEST-STD-MULTIIMG', 'title': 'ACME-TEST Five images', 'class': 'grocery', 'images': 5,
     'category': 'Eggs', 'stock': [stock('12.00')], 'purpose': 'Gallery ordering'},
    {'upc': 'ACME-TEST-STD-PRIVATE', 'title': 'ACME-TEST Not public', 'class': 'grocery', 'images': 1,
     'is_public': False, 'stock': [stock('5.00')], 'purpose': 'Hidden from storefront and search'},
    {'upc': 'ACME-TEST-STD-NOSTOCKREC', 'title': 'ACME-TEST No stock record', 'class': 'grocery', 'images': 1,
     'category': 'Eggs', 'stock': [], 'purpose': 'No stock record: unavailable'},
    {'upc': 'ACME-TEST-STD-OPTIONS', 'title': 'ACME-TEST With options', 'class': 'apparel', 'images': 1,
     'category': 'T-Shirts', 'stock': [stock('15.00')], 'all_options': True,
     'purpose': 'Product options (every type, required and optional) on add-to-basket'},
    {'upc': 'ACME-TEST-STD-LONG', 'title': LONG_TEXT[:250], 'description': LONG_TEXT * 5, 'class': 'grocery',
     'images': 1, 'category': 'Eggs', 'stock': [stock('3.00')], 'purpose': 'Long, unicode and RTL text layout'},
    {'upc': 'ACME-TEST-STD-XSS', 'title': XSS_TEXT, 'description': '<p>{}</p>'.format(XSS_TEXT), 'class': 'grocery',
     'images': 1, 'category': 'Eggs', 'stock': [stock('3.00')], 'purpose': 'Output encoding of titles and text'},
    {'upc': 'ACME-TEST-DIGITAL-001', 'title': 'ACME-TEST Digital download', 'class': 'digital', 'images': 1,
     'category': 'Digital', 'stock': [stock('19.00', num_in_stock=0)], 'minimal': True,
     'purpose': 'Non-shippable: checkout skips shipping'},
    {'upc': 'ACME-TEST-SERVICE-001', 'title': 'ACME-TEST Service', 'class': 'service', 'images': 0,
     'stock': [stock('25.00', num_in_stock=0)], 'purpose': 'Not stock-tracked: always available'},
    {'upc': 'ACME-TEST-KITCHENSINK', 'title': 'ACME-TEST Kitchen sink', 'class': 'kitchen_sink', 'images': 1,
     'stock': [stock('42.00')], 'all_attribute_values': True, 'purpose': 'Every attribute type filled in'},
    # Stock and price states.
    {'upc': 'ACME-TEST-STOCK-LOW', 'title': 'ACME-TEST Low stock', 'class': 'grocery', 'images': 1,
     'category': 'Eggs', 'stock': [stock('6.00', num_in_stock=3, threshold=5)], 'minimal': True,
     'purpose': 'Low stock: available with low-stock signal'},
    {'upc': 'ACME-TEST-STOCK-OUT', 'title': 'ACME-TEST Out of stock', 'class': 'grocery', 'images': 1,
     'category': 'Eggs', 'stock': [stock('6.00', num_in_stock=0)], 'minimal': True, 'purpose': 'Out of stock'},
    {'upc': 'ACME-TEST-STOCK-ALLOC', 'title': 'ACME-TEST Fully allocated', 'class': 'grocery', 'images': 1,
     'category': 'Eggs', 'stock': [stock('6.00', num_in_stock=5, allocated=5)],
     'purpose': 'All stock allocated: unavailable'},
    {'upc': 'ACME-TEST-STOCK-OVERALLOC', 'title': 'ACME-TEST Over-allocated', 'class': 'grocery', 'images': 1,
     'category': 'Eggs', 'stock': [stock('6.00', num_in_stock=2, allocated=4)],
     'purpose': 'Allocated beyond stock: unavailable, no negative count'},
    {'upc': 'ACME-TEST-STOCK-PARTNERS', 'title': 'ACME-TEST Two partners', 'class': 'grocery', 'images': 1,
     'category': 'Eggs', 'stock': [stock('8.00'), stock('7.00', partner=PARTNER_B)],
     'purpose': 'Two stock records: strategy picks one'},
    {'upc': 'ACME-TEST-STOCK-NOPRICE', 'title': 'ACME-TEST No price', 'class': 'grocery', 'images': 1,
     'category': 'Eggs', 'stock': [stock(None)], 'purpose': 'Stock record without price: price unavailable'},
    {'upc': 'ACME-TEST-STOCK-FREE', 'title': 'ACME-TEST Zero price', 'class': 'grocery', 'images': 1,
     'category': 'Eggs', 'stock': [stock('0.00')], 'purpose': 'Free item checkout'},
    {'upc': 'ACME-TEST-STOCK-CENT', 'title': 'ACME-TEST One cent', 'class': 'grocery', 'images': 1,
     'category': 'Eggs', 'stock': [stock('0.01')], 'purpose': 'Smallest price: rounding'},
    {'upc': 'ACME-TEST-STOCK-MAX', 'title': 'ACME-TEST Large price', 'class': 'grocery', 'images': 1,
     'category': 'Eggs', 'stock': [stock('99999.99')], 'purpose': 'Large price: display and totals'},
]

# Recommended products for ACME-TEST-STD-001.
RECOMMENDATIONS = {'ACME-TEST-STD-001': ['ACME-TEST-STD-NOIMG', 'ACME-TEST-STOCK-LOW', 'ACME-TEST-STD-MULTIIMG']}

# Parent products. ``variants``: (color, size, price, num_in_stock, is_public).
PARENTS = [
    {'upc': 'ACME-TEST-HOODIE', 'title': 'ACME-TEST Hoodie', 'category': 'Hoodies', 'minimal': True,
     'variants': [('red', 'M', '30.00', 5, True), ('blue', 'L', '35.00', 5, True), ('black', 'XL', '20.00', 0, True)],
     'purpose': 'Cheapest child out of stock: card shows cheapest buyable price (30.00)'},
    {'upc': 'ACME-TEST-TSHIRT', 'title': 'ACME-TEST T-Shirt', 'category': 'T-Shirts', 'minimal': True,
     'variants': [('red', 'S', '10.00', 5, True), ('blue', 'M', '12.50', 5, True), ('green', 'L', '15.00', 5, True)],
     'purpose': 'All variants in stock at different prices'},
    {'upc': 'ACME-TEST-SOLDOUT', 'title': 'ACME-TEST Sold out', 'category': 'Hoodies',
     'variants': [('red', 'S', '22.00', 0, True), ('blue', 'M', '24.00', 0, True)],
     'purpose': 'Every variant out of stock: parent price unavailable'},
    {'upc': 'ACME-TEST-SINGLEVAR', 'title': 'ACME-TEST Single variant', 'category': 'T-Shirts',
     'variants': [('black', 'M', '18.00', 5, True)], 'purpose': 'Parent with one variant'},
    {'upc': 'ACME-TEST-MIXEDPRIV', 'title': 'ACME-TEST Mixed visibility', 'category': 'T-Shirts',
     'variants': [('red', 'M', '11.00', 5, True), ('blue', 'L', '9.00', 5, False)],
     'purpose': 'One variant not public'},
    {'upc': 'ACME-TEST-SEARCHVAR', 'title': 'ACME-TEST Searchable variants', 'category': 'Hoodies',
     'variants': [('green', 'S', '27.00', 5, True), ('black', 'L', '29.00', 5, True)],
     'purpose': 'Search by a variant value (e.g. "green") finds the parent'},
]

# Payment methods. ``env``: environment variables holding sandbox credentials, by field.
# Without them a method gets ``_FAKE_`` placeholders and stays inactive.
STRIPE_ENV = {'publishable_key': 'SEED_STRIPE_TEST_PUBLISHABLE_KEY', 'secret_key': 'SEED_STRIPE_TEST_SECRET_KEY',
              'signing_secret_key': 'SEED_STRIPE_TEST_SIGNING_SECRET'}
PAYPAL_ENV = {'publishable_key': 'SEED_PAYPAL_SANDBOX_CLIENT_ID', 'secret_key': 'SEED_PAYPAL_SANDBOX_SECRET'}
EASYPAISA_ENV = {'publishable_key': 'SEED_EASYPAISA_SANDBOX_STORE_ID',
                 'secret_key': 'SEED_EASYPAISA_SANDBOX_SECRET', 'signing_secret_key': 'SEED_EASYPAISA_SANDBOX_HASH_KEY'}

GATEWAYS = [('cod', 'Cash on delivery'), ('stripe', 'Stripe'), ('paypal', 'PayPal'), ('easypaisa', 'Easypaisa')]

PAYMENT_METHODS = [
    {'title': 'ACME-TEST COD', 'gateway': 'cod', 'active': True, 'charges': D('0'), 'minimal': True,
     'purpose': 'Cash on delivery, no fee'},
    {'title': 'ACME-TEST COD + fee', 'gateway': 'cod', 'active': True, 'charges': D('2.500'),
     'purpose': 'Non-refundable COD charge added to totals'},
    {'title': 'ACME-TEST Stripe', 'gateway': 'stripe', 'active': True, 'currency': 'USD', 'factor': 100,
     'env': STRIPE_ENV, 'minimal': True, 'purpose': 'Card checkout in Stripe test mode'},
    {'title': 'ACME-TEST Stripe JPY', 'gateway': 'stripe', 'active': False, 'currency': 'JPY', 'factor': 1,
     'env': STRIPE_ENV, 'purpose': 'Zero-decimal currency factor (switch on to test)'},
    {'title': 'ACME-TEST Stripe + fee', 'gateway': 'stripe', 'active': False, 'currency': 'USD', 'factor': 100,
     'charges': D('2.500'), 'env': STRIPE_ENV,
     'purpose': 'Fee of 2.50 with factor 100: adds 2.50, not 250.00 (#77; switch on to test)'},
    {'title': 'ACME-TEST PayPal', 'gateway': 'paypal', 'active': True, 'currency': 'USD', 'factor': 1,
     'env': PAYPAL_ENV, 'purpose': 'PayPal sandbox buttons'},
    # Active only with sandbox keys and a non-production EASYPAISA_ENDPOINT_URL (#72).
    {'title': 'ACME-TEST Easypaisa', 'gateway': 'easypaisa', 'active': True, 'needs_sandbox_endpoint': True,
     'currency': 'PKR', 'factor': 1, 'env': EASYPAISA_ENV,
     'purpose': 'Needs EASYPAISA_ENDPOINT_URL set to the provider sandbox'},
    {'title': 'ACME-TEST Inactive', 'gateway': 'cod', 'active': False, 'purpose': 'Inactive: hidden at checkout'},
]

# Shipping methods (OrderAndItemCharges). ``countries``: None = all, 'domestic', or a list of ISO codes.
SHIPPING_METHODS = [
    {'code': 'acme-test-free', 'name': 'ACME-TEST Free shipping', 'per_order': D('0'), 'per_item': D('0'),
     'minimal': True, 'purpose': 'Free shipping'},
    {'code': 'acme-test-flat', 'name': 'ACME-TEST Flat rate', 'per_order': D('5.00'), 'per_item': D('0'),
     'minimal': True, 'purpose': 'Flat rate per order'},
    {'code': 'acme-test-per-item', 'name': 'ACME-TEST Per item', 'per_order': D('0'), 'per_item': D('1.50'),
     'purpose': 'Charge per item'},
    {'code': 'acme-test-mixed', 'name': 'ACME-TEST Order + item', 'per_order': D('3.00'), 'per_item': D('1.00'),
     'purpose': 'Per order plus per item'},
    {'code': 'acme-test-free-over', 'name': 'ACME-TEST Free over 50', 'per_order': D('7.00'), 'per_item': D('0'),
     'threshold': D('50.00'), 'purpose': 'Free above 50.00; test just below and above'},
    {'code': 'acme-test-domestic', 'name': 'ACME-TEST Domestic', 'per_order': D('2.00'), 'per_item': D('0'),
     'countries': 'domestic', 'purpose': 'Only for the domestic country'},
    {'code': 'acme-test-intl', 'name': 'ACME-TEST International', 'per_order': D('15.00'), 'per_item': D('0'),
     'countries': ['US', 'DE', 'CA', 'AE'], 'purpose': 'Only for listed foreign countries'},
]

# Customers and staff. Passwords come from SEED_USER_PASSWORD or are generated and printed once.
CUSTOMERS = [
    {'email': 'customer@example.test', 'first_name': 'Acme', 'last_name': 'Customer', 'minimal': True,
     'addresses': ['domestic', 'US'], 'purpose': 'Customer with domestic and international addresses'},
    {'email': 'customer-noaddr@example.test', 'first_name': 'Acme', 'last_name': 'Noaddress', 'addresses': [],
     'purpose': 'Customer with no saved address'},
]
STAFF = {'email': 'staff@example.test', 'first_name': 'Acme', 'last_name': 'Staff', 'minimal': True,
         'permissions': ['payment.view_payments_dashboard', 'payment.change_paymentmethod'],
         'purpose': 'Store staff with payment dashboard permissions'}
SEEDED_EMAIL_DOMAIN = '@example.test'

# Flat pages the menus link to. Attached to the store's Site rows; reset deletes ``/acme-test/`` URLs only.
FLAT_PAGES = [
    {'url': '/acme-test/about/', 'title': 'ACME-TEST About', 'minimal': False,
     'content': '<p>ACME-TEST synthetic page. Not real content.</p>', 'purpose': 'Menu link to a flat page'},
    {'url': '/acme-test/privacy/', 'title': 'ACME-TEST Privacy', 'minimal': True,
     'content': '<p>ACME-TEST synthetic page. Not a real policy.</p>', 'purpose': 'Footer bottom-row link'},
    {'url': '/acme-test/terms/', 'title': 'ACME-TEST Terms', 'minimal': True,
     'content': '<p>ACME-TEST synthetic page. Not real terms.</p>', 'purpose': 'Footer bottom-row link'},
]


# Navigation menus. ``link``: (type, key) where type is category (category name under ACME-TEST Root),
# product (UPC), page (flat page URL) or url. ``image``: a generated mega-menu image. At most 3 levels.
def item(label, link, purpose, children=(), minimal=False, **extra):
    return dict({'label': label, 'link': link, 'purpose': purpose, 'children': list(children),
                 'minimal': minimal}, **extra)


MENUS = [
    {'title': 'ACME-TEST Main menu', 'primary': True, 'minimal': True,
     'purpose': 'Primary menu: the storefront "Departments" mega-menu', 'items': [
         item('Clothing', ('category', 'Clothing'), 'Top-level column with image', image=True, minimal=True,
              children=[
                  item('Hoodies', ('category', 'Hoodies'), 'Second level', minimal=True, children=[
                      item('ACME-TEST Hoodie', ('product', 'ACME-TEST-HOODIE'), 'Third level, product link',
                           minimal=True)]),
                  item('T-Shirts', ('category', 'T-Shirts'), 'Sibling ordering')]),
         item('Grocery', ('category', 'Grocery'), 'Second column with image', image=True, minimal=True, children=[
             item('Eggs', ('category', 'Eggs'), 'Category link', minimal=True),
             item('Standard product', ('product', 'ACME-TEST-STD-001'), 'Product link', minimal=True)]),
         item('Help', ('url', '/'), 'Column without image', children=[
             item('About', ('page', '/acme-test/about/'), 'Flat page link'),
             item('External (new tab)', ('url', 'https://example.test/'), 'Opens in a new tab', new_tab=True)]),
         item('Hidden item', ('url', '/'), 'Hidden: item and subtree skipped', visible=False, children=[
             item('Child of hidden item', ('url', '/'), 'Skipped with its hidden parent')]),
         item('Broken: hidden category', ('category', 'Hidden category'), 'Non-public category: skipped'),
         item('Broken: private product', ('product', 'ACME-TEST-STD-PRIVATE'), 'Non-public product: skipped'),
         item(XSS_TEXT[:255], ('url', '/'), 'Label is escaped'),
         # 150, not 255: a longer unicode label transliterates to a slug over 255 characters and fails to save.
         item(LONG_TEXT[:150], ('url', '/'), 'Long, unicode and RTL label'),
     ]},
    {'title': 'ACME-TEST Secondary menu', 'primary': False,
     'purpose': 'Not primary: never shown on the storefront', 'items': [
         item('Secondary only', ('url', '/'), 'Must not appear in the storefront menu')]},
    {'title': 'ACME-TEST Footer menu', 'footer': True, 'minimal': True,
     'purpose': 'Footer menu: items with children are columns, items without are the bottom row', 'items': [
         item('Shop', ('category', 'Clothing'), 'Footer column heading', minimal=True, children=[
             item('Eggs', ('category', 'Eggs'), 'Footer column link', minimal=True),
             item('Hoodies', ('category', 'Hoodies'), 'Footer column link', minimal=True)]),
         item('Help', ('url', '/'), 'Second footer column', minimal=True, children=[
             item('Contact', ('url', '/'), 'Footer column link', minimal=True, children=[
                 item('Third level', ('url', '/'), 'Deeper than the footer shows: not rendered')])]),
         item('Privacy', ('page', '/acme-test/privacy/'), 'Bottom-row link', minimal=True),
         item('Terms', ('page', '/acme-test/terms/'), 'Bottom-row link', minimal=True),
     ]},
]

# Footer settings for the eggs footer. ``copyright_text`` starts with ACME-TEST: that is how the seeder knows the
# row is its own (it never changes or deletes a store's own footer settings).
FOOTER = {
    'copyright_text': 'ACME-TEST © Sandbox store. Not a real shop.',
    'show_account_links': True,
    'show_contact': True,
    'show_payment_methods': True,
    'features': [
        {'icon': 'delivery', 'title': 'ACME-TEST Delivery', 'text': 'Synthetic promise box. Not a real offer.'},
        {'icon': 'support', 'title': 'ACME-TEST Support', 'text': 'Synthetic promise box.'},
        {'icon': 'card', 'title': XSS_TEXT[:60], 'text': 'Title is escaped'},
    ],
    'social_links': {'facebook': 'https://example.test/acme-test/facebook',
                     'instagram': 'https://example.test/acme-test/instagram',
                     'x': 'https://example.test/acme-test/x'},
}


# Banners. ``slug`` is where the theme shows it ('main-banner' = eggs catalogue page). Slides are keyed by their
# index here. ``expect_live``: shown on the storefront right after seeding (used by the tests).
# ``starts_in_days`` / ``ends_in_days`` are relative to the run, so every run restores the state.
def slide(heading, purpose, expect_live=True, minimal=False, **extra):
    return dict({'heading': heading, 'purpose': purpose, 'expect_live': expect_live, 'minimal': minimal,
                 'subheading': '', 'button_text': '', 'link': None, 'color': '#F4C542', 'text_color': '#222222',
                 'image': True, 'mobile_image': False, 'visible': True}, **extra)


BANNERS = [
    {'title': 'ACME-TEST Home slider', 'slug': 'main-banner', 'minimal': True,
     'purpose': 'Home page slider (eggs catalogue page)', 'slides': [
         slide('Fresh ACME-TEST eggs', 'Happy path: button to a category, mobile image', minimal=True,
               subheading='Synthetic sandbox slide', button_text='Shop eggs', link=('category', 'Eggs'),
               mobile_image=True),
         slide('ACME-TEST Hoodie', 'Dark background, light text, product link', subheading='Product link',
               button_text='View hoodie', link=('product', 'ACME-TEST-HOODIE'), color='#264653',
               text_color='#FFFFFF'),
         slide('Heading only', 'No subheading and no button'),
         slide('External link', 'Button to an external URL', button_text='Visit example.test',
               link=('url', 'https://example.test/'), color='#2A9D8F', text_color='#FFFFFF'),
         slide('In schedule window', 'Started yesterday, ends in 30 days: live', starts_in_days=-1,
               ends_in_days=30, color='#8AB17D'),
         slide('Hidden slide', 'Switched off: not shown', expect_live=False, visible=False),
         slide('Scheduled slide', 'Starts in 30 days: not shown yet', expect_live=False, starts_in_days=30),
         slide('Ended slide', 'Ended yesterday: not shown any more', expect_live=False, starts_in_days=-30,
               ends_in_days=-1),
         slide('No image', 'Visible but no image: not shown', expect_live=False, image=False),
         slide('Broken link', 'Button to a private product: shown without a link', button_text='Broken',
               link=('product', 'ACME-TEST-STD-PRIVATE'), color='#E76F51'),
         slide(XSS_TEXT[:120], 'Heading and subheading are escaped', subheading=XSS_TEXT[:255]),
     ]},
    {'title': 'ACME-TEST Unplaced banner', 'slug': 'acme-test-unplaced',
     'purpose': 'No placement: dashboard shows no badge, theme never renders it', 'slides': [
         slide('Unplaced slide', 'Live but on a banner no theme shows')]},
]


# Announcement bar (eggs top bar). Messages are keyed by their text, which always starts with ACME-TEST, so reset
# can tell them from the store's own. ``expect_live``: shown on the storefront right after seeding (used by the
# tests). Seven messages: with the three the theme starts with, the bar is exactly at its limit of ten.
def announcement(text, purpose, expect_live=True, minimal=False, **extra):
    return dict({'text': text, 'purpose': purpose, 'expect_live': expect_live, 'minimal': minimal, 'link': None,
                 'visible': True}, **extra)


ANNOUNCEMENT_BAR = {'show_messages': True, 'autoplay': True, 'interval_seconds': 5, 'style': 'dark',
                    'purpose': 'Rotating messages on, 5 seconds each, dark style'}
ANNOUNCEMENTS = [
    announcement('ACME-TEST free delivery on eggs', 'Happy path: links to a category', minimal=True,
                 link=('category', 'Eggs')),
    announcement('ACME-TEST external link to example.test', 'Links to an external URL (rel=noopener)',
                 link=('url', 'https://example.test/')),
    announcement(XSS_TEXT[:120], 'Text is escaped, never run'),
    announcement(LONG_TEXT[:120], 'Long, unicode and RTL text: one line, truncated on phones'),
    announcement('ACME-TEST hidden message', 'Switched off: not shown', expect_live=False, visible=False),
    announcement('ACME-TEST scheduled message', 'Starts in 30 days: not shown yet', expect_live=False,
                 starts_in_days=30),
    announcement('ACME-TEST ended message', 'Ended yesterday: not shown any more', expect_live=False,
                 starts_in_days=-30, ends_in_days=-1),
]

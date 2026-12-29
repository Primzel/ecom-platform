"""Which currencies each payment gateway can charge in.

``None`` means the gateway takes any currency (or, for cash on delivery, needs no gateway). A slug that isn't listed
here supports nothing: a new gateway must be added before a store can keep it active through a currency change.
"""

SUPPORTED_CURRENCIES = {
    'cod': None,
    'stripe': None,
    'easypaisa': frozenset({'PKR'}),
    # PayPal's documented checkout currencies.
    'paypal': frozenset({
        'AUD', 'BRL', 'CAD', 'CHF', 'CNY', 'CZK', 'DKK', 'EUR', 'GBP', 'HKD', 'HUF', 'ILS', 'JPY', 'MXN', 'MYR',
        'NOK', 'NZD', 'PHP', 'PLN', 'SEK', 'SGD', 'THB', 'TWD', 'USD',
    }),
}


def gateway_supports(slug, code):
    """True when the gateway `slug` can charge in `code`. Unknown gateways support nothing (fail closed)."""
    if slug not in SUPPORTED_CURRENCIES:
        return False
    supported = SUPPORTED_CURRENCIES[slug]
    return supported is None or code in supported

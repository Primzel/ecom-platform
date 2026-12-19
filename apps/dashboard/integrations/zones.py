"""Which kind of page a request is, and so which tags may run on it."""
GENERAL = 'general'      # catalogue, basket, CMS pages: catalog tags and custom scripts
CHECKOUT = 'checkout'    # checkout steps, account, login: catalog tags only
PAYMENT = 'payment'      # payment forms and gateway callbacks: nothing
DASHBOARD = 'dashboard'  # dashboard and admin: nothing, and no CSP header

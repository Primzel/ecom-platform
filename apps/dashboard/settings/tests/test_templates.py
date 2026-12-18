"""Theme templates that show the store's settings must cope with no settings, no logo and no phone."""
from django.template import Context, Template

from apps.dashboard.settings.tests.utils import TenantTestCase, make_setting

EGGS_BRAND = 'templates/eggs/templates/oscar/partials/brand.html'
EGGS_TOPBAR = 'templates/eggs/templates/oscar/partials/nav_accounts.html'
LOCALHOST_BRAND = 'templates/localhost_db/templates/oscar/partials/brand.html'


def render(path, setting):
    with open(path) as source:
        return Template(source.read()).render(Context({'setting': setting, 'homepage_url': '/'}))


class BrandTests(TenantTestCase):
    def test_without_a_logo_the_store_name_is_shown_as_escaped_text(self):
        setting = make_setting(store_name='ACME-TEST <b>Store</b>')
        for path in (EGGS_BRAND, LOCALHOST_BRAND):
            with self.subTest(path=path):
                html = render(path, setting)
                self.assertIn('ACME-TEST &lt;b&gt;Store&lt;/b&gt;', html)
                self.assertNotIn('<b>Store</b>', html)
                self.assertNotIn('<img', html)

    def test_with_a_logo_an_image_is_shown(self):
        # Eggs only: the localhost_db partial passes image.url (a string) to the thumbnail tag, which doesn't
        # resolve against the tests' temporary storage. Its logo branch is unchanged apart from the guard.
        html = render(EGGS_BRAND, make_setting(logo=True))
        self.assertIn('<img', html)
        self.assertIn('alt="ACME-TEST Store"', html)

    def test_without_settings_nothing_breaks(self):
        for path in (EGGS_BRAND, LOCALHOST_BRAND):
            with self.subTest(path=path):
                self.assertNotIn('<img', render(path, None))


class TopbarTests(TenantTestCase):
    def test_phone_is_shown_only_when_set(self):
        self.assertNotIn('tel:', render(EGGS_TOPBAR, make_setting()))
        self.assertNotIn('tel:', render(EGGS_TOPBAR, None))

    def test_phone_link(self):
        html = render(EGGS_TOPBAR, make_setting(store_phone_number='+1 (555) 010-0000'))
        self.assertIn('href="tel:+1 (555) 010-0000"', html)

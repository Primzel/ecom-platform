import datetime

from django.contrib.auth.models import AnonymousUser
from django.template import Context, Template

from apps.dashboard.announcements.models import AnnouncementBar
from apps.dashboard.announcements.tests.utils import TenantTestCase, make_bar, make_message

EGGS_TOPBAR = 'templates/eggs/templates/oscar/partials/nav_accounts.html'
XSS = 'ACME-TEST <script>alert("x")</script>'


def render_topbar():
    with open(EGGS_TOPBAR) as source:
        return Template(source.read()).render(Context({'setting': None, 'user': AnonymousUser()}))


class TopbarTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        self.bar = make_bar()

    def test_no_messages_no_markup(self):
        html = render_topbar()
        self.assertNotIn('topbar-messages', html)
        self.assertNotIn('cz-carousel', html)
        self.assertIn('topbar-dark bg-dark', html)

    def test_one_message_has_no_slider(self):
        make_message(self.bar, 'ACME-TEST only')
        html = render_topbar()
        self.assertIn('ACME-TEST only', html)
        self.assertNotIn('cz-carousel', html)
        self.assertNotIn('topbar.js', html)

    def test_several_messages_rotate(self):
        make_message(self.bar, 'ACME-TEST one')
        make_message(self.bar, 'ACME-TEST two', link_type='url', link_url='https://example.test/')
        html = render_topbar()
        self.assertIn('cz-carousel-inner', html)
        self.assertIn('data-carousel-options="{&quot;autoplay&quot;: true, &quot;autoplayTimeout&quot;: 5000', html)
        self.assertIn('<a class="topbar-link" href="https://example.test/" rel="noopener">ACME-TEST two</a>', html)
        self.assertIn('announcements/topbar.js', html)
        # Visible on phones too: the old d-none d-md-block wrapper is gone.
        self.assertNotIn('d-none d-md-block', html)

    def test_text_is_escaped_and_unsafe_urls_are_dropped(self):
        make_message(self.bar, XSS)
        # Written past validation, as old or imported data could be.
        make_message(self.bar, 'ACME-TEST js link', link_type='url', link_url='javascript:alert(1)')
        html = render_topbar()
        self.assertNotIn('<script>alert', html)
        self.assertIn('&lt;script&gt;', html)
        self.assertNotIn('javascript:', html)

    def test_style_class(self):
        AnnouncementBar.objects.update(style='brand')
        self.assertIn('topbar-dark topbar-brand bg-accent', render_topbar())

    def test_hidden_and_scheduled_messages_are_not_rendered(self):
        future = datetime.datetime.now() + datetime.timedelta(days=1)
        make_message(self.bar, 'ACME-TEST hidden', is_visible=False)
        make_message(self.bar, 'ACME-TEST later', starts_at=future)
        html = render_topbar()
        self.assertNotIn('ACME-TEST hidden', html)
        self.assertNotIn('ACME-TEST later', html)

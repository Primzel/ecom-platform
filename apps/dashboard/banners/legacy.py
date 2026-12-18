"""Turns the old free-form slide HTML into the structured slide fields. Used by migration 0006.

First h1-h4 -> heading; first link with a safe URL and some text -> button; other visible text -> subheading.
Script and style contents are dropped. Nothing here is ever rendered as HTML.
"""
import re
from html.parser import HTMLParser

from django.core.exceptions import ValidationError

from apps.dashboard.configurable_menu.links import validate_menu_url

HEADING_TAGS = {'h1', 'h2', 'h3', 'h4'}
SKIP_TAGS = {'script', 'style'}
BLOCK_TAGS = {'p', 'div', 'br', 'li', 'ul', 'ol', 'section', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6'}
# Matches max_length of BannerImage.link_url; a longer href would not fit the column.
MAX_URL_LENGTH = 500
LIMITS = {'heading': 120, 'subheading': 255, 'button_text': 40}


def _text(parts, limit):
    return re.sub(r'\s+', ' ', ''.join(parts)).strip()[:limit].rstrip()


class _SlideParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.heading, self.body, self.button = [], [], []
        self.link_url = ''
        self.in_heading = self.heading_done = self.in_button = False
        self.skip = 0

    def _target(self):
        if self.in_button:
            return self.button
        return self.heading if self.in_heading else self.body

    def handle_starttag(self, tag, attrs):
        if tag in SKIP_TAGS:
            self.skip += 1
            return
        if tag in BLOCK_TAGS:
            self._target().append(' ')
        if tag in HEADING_TAGS and not self.heading_done:
            self.in_heading = True
        elif tag == 'a' and not self.link_url:
            href = (dict(attrs).get('href') or '').strip()
            if len(href) > MAX_URL_LENGTH:
                return
            try:
                validate_menu_url(href)
            except ValidationError:
                return
            self.link_url = href
            self.in_button = True

    def handle_endtag(self, tag):
        if tag in SKIP_TAGS:
            self.skip = max(0, self.skip - 1)
            return
        if tag in HEADING_TAGS and self.in_heading:
            self.in_heading, self.heading_done = False, True
        elif tag == 'a' and self.in_button:
            self.in_button = False
        if tag in BLOCK_TAGS:
            self._target().append(' ')

    def handle_data(self, data):
        if not self.skip:
            self._target().append(data)


def convert_legacy_html(html):
    parser = _SlideParser()
    parser.feed(html or '')
    parser.close()
    button_text = _text(parser.button, LIMITS['button_text'])
    link_url = parser.link_url if button_text else ''
    return {
        'heading': _text(parser.heading, LIMITS['heading']),
        'subheading': _text(parser.body, LIMITS['subheading']),
        'button_text': button_text if link_url else '',
        'link_url': link_url,
    }

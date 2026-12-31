"""Bundled templates pass the image field to {% oscar_thumbnail %}, never its .url.

With file-system storage, .url is "/media/<tenant>/...", which the storage reads as a file name outside its base
directory and refuses (SuspiciousFileOperation), so the logo never renders. The field works on every storage.
"""
import re
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

THUMBNAIL_OF_URL = re.compile(r'{%\s*oscar_thumbnail\s+[\w.]+\.url\b')
ROOTS = ('templates', 'themes', 'apps')


class ThumbnailSourceTests(SimpleTestCase):
    def test_no_template_thumbnails_a_url(self):
        base = Path(settings.BASE_DIR)
        offenders = [
            '{}:{}'.format(path.relative_to(base), number)
            for root in ROOTS
            for path in (base / root).rglob('*.html')
            for number, line in enumerate(path.read_text(encoding='utf-8', errors='replace').splitlines(), 1)
            if THUMBNAIL_OF_URL.search(line)
        ]
        self.assertEqual(offenders, [])

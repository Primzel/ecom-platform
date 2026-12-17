"""Minimal client for the PrestaShop Webservice API (read-only)."""
import logging

import requests

logger = logging.getLogger('primzel.logger')

IMAGE_EXTENSIONS = {'image/jpeg': 'jpg', 'image/png': 'png', 'image/gif': 'gif', 'image/webp': 'webp'}


class PrestaShopError(Exception):
    pass


class PrestaShopClient:
    """Reads resources from ``<host>/api``.

    Authenticates with the webservice key as the HTTP Basic username (empty password).
    The key is never included in logs or error messages.
    """

    def __init__(self, host, ws_key, session=None, page_size=100, timeout=30):
        self.base_url = host.rstrip('/') + '/api'
        self._auth = (ws_key, '')
        self.session = session or requests.Session()
        self.page_size = page_size
        self.timeout = timeout

    def _get(self, path, params=None):
        url = '{}/{}'.format(self.base_url, path)
        response = self.session.get(url, params=params, auth=self._auth, timeout=self.timeout)
        if not response.ok:
            raise PrestaShopError('GET {} failed with HTTP {}'.format(url, response.status_code))
        return response

    def list(self, resource, **filters):
        """Yield every ``resource`` record (``display=full``), page by page."""
        offset = 0
        while True:
            params = {'output_format': 'JSON', 'display': 'full',
                      'limit': '{},{}'.format(offset, self.page_size)}
            params.update(filters)
            data = self._get(resource, params).json()
            # PrestaShop answers an empty result with a bare [] instead of {"<resource>": []}.
            records = data.get(resource, []) if isinstance(data, dict) else []
            logger.debug('prestashop %s: fetched %d from offset %d', resource, len(records), offset)
            yield from records
            if len(records) < self.page_size:
                return
            offset += self.page_size

    def product_image(self, product_id, image_id):
        """Return ``(bytes, file_extension)`` for one product image."""
        response = self._get('images/products/{}/{}'.format(product_id, image_id))
        content_type = (response.headers.get('Content-Type') or '').split(';')[0].strip()
        return response.content, IMAGE_EXTENSIONS.get(content_type, 'jpg')

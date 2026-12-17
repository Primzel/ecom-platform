"""Minimal read-only client for the PrestaShop 9 Admin API (OAuth2 client credentials).

Endpoints and scopes follow PrestaShop's ps_apiresources module:
  POST /admin-api/access_token          (client_credentials grant)
  GET  /admin-api/products              product_read   paginated (offset/limit -> items, totalItems)
  GET  /admin-api/products/{id}         product_read
  GET  /admin-api/products/{id}/images  product_read
  GET  /admin-api/categories            category_read  paginated
  GET  /admin-api/categories/{id}       category_read
The client secret and access token are never logged or put in error messages, and the token
is only ever sent to <host>/admin-api.
"""
import logging
import time
from urllib.parse import urlparse

import requests

from utils.prestashop.client import IMAGE_EXTENSIONS, PrestaShopError

logger = logging.getLogger('primzel.logger')

READ_SCOPES = ('product_read', 'category_read')


class AdminApiClient:
    def __init__(self, host, client_id, client_secret, scopes=READ_SCOPES, session=None, page_size=50, timeout=30):
        self.base_url = host.rstrip('/') + '/admin-api'
        self._client_id = client_id
        self._client_secret = client_secret
        self.scopes = tuple(scopes)
        self.session = session or requests.Session()
        self.page_size = page_size
        self.timeout = timeout
        self._token = None
        self._token_expires_at = 0

    def _fetch_token(self):
        data = [('grant_type', 'client_credentials'), ('client_id', self._client_id),
                ('client_secret', self._client_secret)] + [('scope[]', scope) for scope in self.scopes]
        response = self.session.post(self.base_url + '/access_token', data=data, timeout=self.timeout)
        payload = self._json(response)
        if not response.ok or not payload.get('access_token'):
            # OAuth error fields (error, hint) are safe to show; the request body is not.
            detail = ': '.join(str(payload[k]) for k in ('error', 'hint') if payload.get(k))
            raise PrestaShopError('Admin API token request failed with HTTP {}{}'.format(
                response.status_code, ' ({})'.format(detail) if detail else ''))
        self._token = payload['access_token']
        # Renew a little before it expires.
        self._token_expires_at = time.monotonic() + max(int(payload.get('expires_in') or 3600) - 30, 0)

    def _auth_headers(self):
        if not self._token or time.monotonic() >= self._token_expires_at:
            self._fetch_token()
        return {'Authorization': 'Bearer ' + self._token, 'Accept': 'application/json'}

    @staticmethod
    def _json(response):
        try:
            return response.json() or {}
        except ValueError:
            return {}

    def _request(self, path, params=None):
        url = '{}/{}'.format(self.base_url, path)
        response = self.session.get(url, params=params, headers=self._auth_headers(), timeout=self.timeout)
        if response.status_code == 401:
            # Token revoked or expired early: get a new one once.
            self._token = None
            response = self.session.get(url, params=params, headers=self._auth_headers(), timeout=self.timeout)
        if response.status_code == 403:
            raise PrestaShopError('GET {} failed with HTTP 403: the API client needs the {} scopes'.format(
                url, ' and '.join(self.scopes)))
        if not response.ok:
            raise PrestaShopError('GET {} failed with HTTP {}'.format(url, response.status_code))
        return self._json(response)

    def get(self, path):
        return self._request(path)

    def list(self, path, paginate=True):
        """Yield every item of a collection, following offset/limit pagination."""
        offset = 0
        while True:
            params = {'offset': offset, 'limit': self.page_size} if paginate else None
            data = self._request(path, params)
            if isinstance(data, list):
                yield from data
                return
            items = data.get('items') or []
            logger.debug('prestashop admin-api %s: fetched %d from offset %d', path, len(items), offset)
            yield from items
            offset += len(items)
            total = data.get('totalItems')
            if not paginate or not items or len(items) < self.page_size or (total is not None and offset >= total):
                return

    def download(self, url):
        """Download a public image URL. The access token is never sent here."""
        if urlparse(url).scheme not in ('http', 'https'):
            raise PrestaShopError('Refusing to download non-http(s) image URL')
        response = self.session.get(url, timeout=self.timeout)
        if not response.ok:
            raise PrestaShopError('GET image failed with HTTP {}'.format(response.status_code))
        content_type = (response.headers.get('Content-Type') or '').split(';')[0].strip()
        return response.content, IMAGE_EXTENSIONS.get(content_type, 'jpg')

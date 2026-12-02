"""Fetch a public Scholar profile for scholarly's pinned HTML parser."""

import logging
import re
from urllib.parse import parse_qsl, urlencode, urlsplit


BLOCKED_EXIT_CODE = 75


class ScholarBlockedError(RuntimeError):
    """The profile cannot be collected by retrying the current configuration."""


class ProfileNavigator:
    """Only the profile-page navigation interface used by AuthorParser 1.5.1.

    This deliberately does not use scholarly's Navigator: its 403/CAPTCHA
    branches can wait indefinitely, regardless of set_retries().
    """

    def __init__(self, session, serpapi_key=''):
        self.session = session
        self.serpapi_key = serpapi_key
        self.logger = logging.getLogger(__name__)

    def _get_soup(self, path):
        from bs4 import BeautifulSoup

        if not path.startswith('/citations?'):
            raise ValueError('Only Google Scholar profile pages are supported.')
        params = dict(parse_qsl(urlsplit(path).query))
        scholar_id = params.pop('user', '')
        if not re.fullmatch(r'[A-Za-z0-9_-]+', scholar_id):
            raise ScholarBlockedError('GOOGLE_SCHOLAR_ID must be the ID from the public profile URL.')
        if 'cstart' in params:
            raise ScholarBlockedError(
                'Google Scholar disallows automated profile pagination. The snapshot would be incomplete.'
            )

        if self.serpapi_key:
            response = self._fetch_via_serpapi(scholar_id)
        else:
            response = self._fetch_direct(scholar_id, params)

        soup = BeautifulSoup(response.text.replace('\xa0', ' '), 'html.parser')
        if soup.select_one('#gs_captcha_ccl, #recaptcha, #captcha-form, .g-recaptcha, .rc-doscaptcha-body'):
            raise ScholarBlockedError('Google Scholar returned a CAPTCHA page.')
        response.raise_for_status()
        if soup.find(id='gsc_prf_in') is None or soup.find(id='gsc_bpf_more') is None:
            raise RuntimeError('Google Scholar response is missing expected profile elements.')
        return soup

    def _fetch_via_serpapi(self, scholar_id):
        from curl_cffi.requests.exceptions import RequestException

        self.logger.info('Fetching the Google Scholar profile through SerpApi')
        try:
            response = self.session.get(
                'https://serpapi.com/search',
                params={
                    'engine': 'google_scholar_author',
                    'author_id': scholar_id,
                    'hl': 'en',
                    'num': 100,
                    'output': 'html',
                    'api_key': self.serpapi_key,
                },
                timeout=45,
                allow_redirects=False,
            )
        except RequestException:
            # The URL can contain a credential. Log only a fixed message.
            raise RuntimeError('Could not connect to the SerpApi author endpoint.') from None

        status = response.status_code
        self.logger.info('SerpApi returned HTTP %s', status)
        if status in (401, 402, 403, 429):
            raise ScholarBlockedError(f'SerpApi refused the request (HTTP {status}). Check the key and quota.')
        if status >= 500:
            raise RuntimeError(f'SerpApi author endpoint is unavailable (HTTP {status}).')
        if status != 200:
            raise ScholarBlockedError(f'SerpApi author endpoint returned HTTP {status}.')
        return response

    def _fetch_direct(self, scholar_id, params):
        # Scholar's robots.txt allows the /citations?user= prefix and disallows pagination.
        query = urlencode({'user': scholar_id, **params})
        self.logger.info('Fetching the public Google Scholar profile')
        response = self.session.get(
            'https://scholar.google.com/citations?' + query,
            timeout=30,
            max_redirects=3,
        )
        self.logger.info('Google Scholar returned HTTP %s', response.status_code)
        if response.status_code in (401, 403, 429):
            raise ScholarBlockedError(f'Google Scholar denied access (HTTP {response.status_code}).')

        destination = urlsplit(response.url)
        if destination.path.startswith('/sorry') or destination.hostname == 'consent.google.com':
            raise ScholarBlockedError('Google Scholar redirected to an access/consent challenge.')
        return response

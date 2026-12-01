"""Bounded browser-style HTTP transport for scholarly's pinned HTML parser."""

import logging
import time
from urllib.parse import urlsplit


BLOCKED_EXIT_CODE = 75


class ScholarBlockedError(RuntimeError):
    """Access was denied; retrying on the same runner is not useful."""


class ProfileNavigator:
    """Only the profile-page navigation interface used by AuthorParser 1.5.1.

    This deliberately does not use scholarly's Navigator: its 403/CAPTCHA
    branches can wait indefinitely, regardless of set_retries().
    """

    def __init__(self, session):
        self.session = session
        self.logger = logging.getLogger(__name__)
        self.request_count = 0

    def _get_soup(self, path):
        from bs4 import BeautifulSoup

        if not path.startswith('/citations?'):
            raise ValueError('Only Google Scholar profile pages are supported.')
        if self.request_count:
            time.sleep(3)  # Space out pagination requests for profiles with >100 papers.
        self.request_count += 1
        self.logger.info('Fetching Scholar profile page %s using Chrome HTTP transport', self.request_count)
        response = self.session.get(
            'https://scholar.google.com' + path,
            timeout=30,
            max_redirects=3,
        )
        self.logger.info('Google Scholar returned HTTP %s', response.status_code)
        if response.status_code in (401, 403, 429):
            raise ScholarBlockedError(f'Google Scholar denied access (HTTP {response.status_code}).')

        destination = urlsplit(response.url)
        if destination.path.startswith('/sorry') or destination.hostname == 'consent.google.com':
            raise ScholarBlockedError('Google Scholar redirected to an access/consent challenge.')
        soup = BeautifulSoup(response.text.replace('\xa0', ' '), 'html.parser')
        if soup.select_one('#gs_captcha_ccl, #recaptcha, #captcha-form, .g-recaptcha, .rc-doscaptcha-body'):
            raise ScholarBlockedError('Google Scholar returned a CAPTCHA page.')
        response.raise_for_status()
        if soup.find(id='gsc_prf_in') is None or soup.find(id='gsc_bpf_more') is None:
            raise RuntimeError('Google Scholar response is missing expected profile elements.')
        return soup

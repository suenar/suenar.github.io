import copy
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import traceback
import unittest
from unittest import mock

import main as crawler
import run as runner
from transport import BLOCKED_EXIT_CODE, ProfileNavigator, ScholarBlockedError


class CrawlerTests(unittest.TestCase):
    def setUp(self):
        self.author = {
            'name': 'Test Author',
            'citedby': 0,
            'publications': [
                {'author_pub_id': 'test:paper', 'num_citations': 0,
                 'bib': {'title': 'A paper'}},
            ],
        }

    def test_valid_zero_counts_keep_the_website_json_format(self):
        with tempfile.TemporaryDirectory() as directory:
            crawler.write_results(crawler.prepare_results(self.author), directory)
            author = json.loads(Path(directory, 'gs_data.json').read_text())
            shield = json.loads(Path(directory, 'gs_data_shieldsio.json').read_text())
        self.assertEqual(author['citedby'], 0)
        self.assertEqual(author['publications']['test:paper']['num_citations'], 0)
        self.assertTrue(author['updated'])
        self.assertEqual(shield, {'schemaVersion': 1, 'label': 'citations', 'message': '0'})

    def test_incomplete_responses_are_rejected(self):
        for field, value in [('name', ''), ('citedby', None), ('citedby', -1),
                             ('citedby', True), ('publications', None)]:
            with self.subTest(field=field, value=value):
                author = dict(self.author, **{field: value})
                with self.assertRaises(ValueError):
                    crawler.prepare_results(author)
        author = copy.deepcopy(self.author)
        del author['publications'][0]['num_citations']
        with self.assertRaises(ValueError):
            crawler.prepare_results(author)

    def test_non_profile_html_can_be_retried_without_extra_profile_requests(self):
        import requests
        from curl_cffi import requests as browser_requests

        blocked = requests.Response()
        blocked.status_code = 200
        blocked.url = 'https://scholar.google.com/citations?user=test'
        blocked._content = b'<html><body>Temporarily unavailable</body></html>'
        profile = requests.Response()
        profile.status_code = 200
        profile.url = blocked.url
        profile._content = b'''
            <div id="gsc_prf_in">Test Author</div>
            <div class="gsc_prf_il">Test University</div>
            <div id="gsc_prf_ivh" class="gsc_prf_il">No verified email</div>
            <table><tr><td class="gsc_rsb_std">0</td><td class="gsc_rsb_std">0</td></tr>
            <tr><td class="gsc_rsb_std">0</td><td class="gsc_rsb_std">0</td></tr>
            <tr><td class="gsc_rsb_std">0</td><td class="gsc_rsb_std">0</td></tr></table>
            <button id="gsc_bpf_more" disabled>Show more</button>
        '''
        with mock.patch.object(browser_requests.Session, 'get', side_effect=[blocked, profile]) as get, \
             mock.patch.object(requests.Session, 'get', side_effect=AssertionError('Legacy transport used')):
            with self.assertRaisesRegex(RuntimeError, 'missing expected profile elements'):
                crawler.fetch_author('test')
            results = crawler.prepare_results(crawler.fetch_author('test'))
        self.assertEqual(get.call_count, 2)  # One request for each attempt.
        for call in get.call_args_list:
            self.assertEqual(call.args[0], 'https://scholar.google.com/citations?user=test&hl=en&pagesize=100')
        self.assertEqual(results['gs_data.json']['name'], 'Test Author')
        self.assertEqual(results['gs_data_shieldsio.json']['message'], '0')

    def test_profile_pagination_is_never_requested(self):
        session = mock.Mock()
        with self.assertRaisesRegex(ScholarBlockedError, 'pagination'):
            ProfileNavigator(session)._get_soup('/citations?hl=en&user=test&cstart=100&pagesize=100')
        session.get.assert_not_called()

    def test_serpapi_supplies_scholar_html_with_one_request(self):
        session = mock.Mock()
        session.get.return_value.status_code = 200
        session.get.return_value.text = '<div id="gsc_prf_in">Test Author</div><button id="gsc_bpf_more" disabled></button>'
        navigator = ProfileNavigator(session, serpapi_key='example-test-key')
        soup = navigator._get_soup('/citations?hl=en&user=test&pagesize=100')

        self.assertEqual(soup.find(id='gsc_prf_in').text, 'Test Author')
        session.get.assert_called_once_with(
            'https://serpapi.com/search',
            params={
                'engine': 'google_scholar_author', 'author_id': 'test', 'hl': 'en',
                'num': 100, 'output': 'html', 'api_key': 'example-test-key',
            },
            timeout=45,
            allow_redirects=False,
        )

    def test_serpapi_key_and_quota_errors_stop_without_falling_back(self):
        for status in (401, 429):
            with self.subTest(status=status):
                session = mock.Mock()
                session.get.return_value.status_code = status
                navigator = ProfileNavigator(session, serpapi_key='example-test-key')
                with self.assertRaisesRegex(ScholarBlockedError, f'HTTP {status}'):
                    navigator._get_soup('/citations?user=test')
                session.get.assert_called_once()

    def test_serpapi_network_error_does_not_expose_key_in_traceback(self):
        from curl_cffi.requests.exceptions import RequestException

        session = mock.Mock()
        session.get.side_effect = RequestException('https://serpapi.com/search?api_key=example-test-key')
        navigator = ProfileNavigator(session, serpapi_key='example-test-key')
        try:
            navigator._get_soup('/citations?user=test')
        except RuntimeError as error:
            self.assertIn('Could not connect to the SerpApi author endpoint', str(error))
            self.assertNotIn('example-test-key', traceback.format_exc())
        else:
            self.fail('Expected the SerpApi network error to propagate')

    def test_denied_responses_and_challenges_stop_after_one_request(self):
        from types import SimpleNamespace

        for status, html, url in [
            (403, '', 'https://scholar.google.com/citations'),
            (429, '', 'https://scholar.google.com/citations'),
            (200, '<form id="captcha-form"></form>', 'https://scholar.google.com/citations'),
            (200, '', 'https://scholar.google.com/sorry/index'),
            (200, '', 'https://consent.google.com/m'),
        ]:
            with self.subTest(status=status, html=html, url=url):
                session = mock.Mock()
                session.get.return_value = SimpleNamespace(status_code=status, text=html, url=url)
                navigator = ProfileNavigator(session)
                with self.assertRaises(ScholarBlockedError):
                    navigator._get_soup('/citations?user=test')
                session.get.assert_called_once()

    def test_blocked_worker_is_not_retried(self):
        with mock.patch.object(runner, 'run_attempt', return_value=BLOCKED_EXIT_CODE) as attempt, \
             mock.patch.object(runner.time, 'sleep') as sleep:
            self.assertEqual(runner.run_with_retries(['unused']), BLOCKED_EXIT_CODE)
        attempt.assert_called_once()
        sleep.assert_not_called()

    def test_blocking_preserves_published_data_and_update_time(self):
        with tempfile.TemporaryDirectory() as directory:
            old_cwd = Path.cwd()
            try:
                os.chdir(directory)
                crawler.write_results(crawler.prepare_results(self.author))
                before = {p.name: p.read_bytes() for p in Path('results').iterdir()}
                with mock.patch.dict(os.environ, {'GOOGLE_SCHOLAR_ID': 'test'}), \
                     mock.patch.object(crawler, 'fetch_author', side_effect=ScholarBlockedError('HTTP 403')):
                    self.assertEqual(crawler.main(), BLOCKED_EXIT_CODE)
                self.assertEqual(before, {p.name: p.read_bytes() for p in Path('results').iterdir()})
            finally:
                os.chdir(old_cwd)

    def test_parser_failure_leaves_previous_files_untouched(self):
        with tempfile.TemporaryDirectory() as directory:
            old_cwd = Path.cwd()
            try:
                os.chdir(directory)
                crawler.write_results(crawler.prepare_results(self.author))
                before = {p.name: p.read_bytes() for p in Path('results').iterdir()}
                with mock.patch.dict(os.environ, {'GOOGLE_SCHOLAR_ID': 'test'}), \
                     mock.patch.object(crawler, 'fetch_author', side_effect=AttributeError(
                         "'NoneType' object has no attribute 'text'")):
                    with self.assertRaises(AttributeError):
                        crawler.main()
                after = {p.name: p.read_bytes() for p in Path('results').iterdir()}
                self.assertEqual(before, after)
            finally:
                os.chdir(old_cwd)

    def test_hung_attempt_is_killed_and_next_attempt_can_succeed(self):
        with tempfile.TemporaryDirectory() as directory:
            counter = Path(directory, 'attempts')
            command = [sys.executable, '-c',
                       'from pathlib import Path; import sys, time; '
                       'p = Path(sys.argv[1]); '
                       'n = int(p.read_text()) + 1 if p.exists() else 1; '
                       'p.write_text(str(n)); time.sleep(30 if n == 1 else 0)', str(counter)]
            status = runner.run_with_retries(command, attempts=2, timeout=1, backoff=0)
            self.assertEqual(status, 0)
            self.assertEqual(counter.read_text(), '2')

    def test_timeout_also_stops_descendant_processes(self):
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory, 'child-finished')
            started = Path(directory, 'child-started')
            child = ('from pathlib import Path; import sys, time; '
                     'Path(sys.argv[2]).touch(); time.sleep(2); Path(sys.argv[1]).touch()')
            parent = ('import subprocess, sys, time; '
                      'subprocess.Popen([sys.executable, "-c", sys.argv[1], sys.argv[2], sys.argv[3]]); '
                      'time.sleep(30)')
            status = runner.run_attempt([sys.executable, '-c', parent, child, str(marker), str(started)], 1)
            self.assertEqual(status, 124)
            self.assertTrue(started.exists())
            time.sleep(1.2)
            self.assertFalse(marker.exists())

    def test_exhausted_retries_fail_instead_of_publishing_stale_data(self):
        with mock.patch.object(runner, 'run_attempt', return_value=1) as attempt, \
             mock.patch.object(runner.time, 'sleep') as sleep:
            self.assertEqual(runner.run_with_retries(['unused']), 1)
        self.assertEqual(attempt.call_count, 3)
        self.assertEqual(sleep.call_args_list, [mock.call(30), mock.call(60)])

    def test_missing_secret_fails_before_starting_a_worker(self):
        with mock.patch.dict(os.environ, {'GOOGLE_SCHOLAR_ID': '   '}), \
             mock.patch.object(runner, 'run_with_retries') as run:
            with self.assertRaisesRegex(SystemExit, 'GOOGLE_SCHOLAR_ID is missing'):
                runner.main()
            run.assert_not_called()


if __name__ == '__main__':
    unittest.main()

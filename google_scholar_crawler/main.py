import json
import logging
from datetime import datetime, timezone
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from transport import BLOCKED_EXIT_CODE, ProfileNavigator, ScholarBlockedError


def get_scholar_id():
    scholar_id = os.environ.get('GOOGLE_SCHOLAR_ID', '').strip()
    if not scholar_id:
        raise SystemExit('GOOGLE_SCHOLAR_ID is missing. Set it in the repository Actions secrets.')
    return scholar_id


def fetch_author(scholar_id):
    from curl_cffi import CurlHttpVersion, requests
    from scholarly.author_parser import AuthorParser
    from scholarly.data_types import AuthorSource

    # search_author_id() already fetches the profile for 'basics'. Starting
    # with an unfilled Author lets fill() get all required sections in one visit.
    author = {
        'container_type': 'Author',
        'source': AuthorSource.AUTHOR_PROFILE_PAGE,
        'scholar_id': scholar_id,
        'filled': [],
    }
    # Use Chrome TLS/HTTP2 and headers, not just a changed User-Agent.
    # Keep scholarly only for parsing, so it cannot start its own retries/proxies.
    with requests.Session(impersonate='chrome', http_version=CurlHttpVersion.V2_0,
                          headers={'Accept-Language': 'en-US,en;q=0.9'}) as session:
        parser = AuthorParser(ProfileNavigator(session))
        return parser.fill(author, sections=['basics', 'indices', 'counts', 'publications'])


def prepare_results(author):
    # An incomplete or blocked response must not replace the published data.
    if not isinstance(author.get('name'), str) or not author['name'].strip():
        raise ValueError('Google Scholar response is missing the author name.')
    if type(author.get('citedby')) is not int or author['citedby'] < 0:
        raise ValueError('Google Scholar response is missing a valid citation count.')
    if not isinstance(author.get('publications'), list):
        raise ValueError('Google Scholar response is missing the publications list.')
    publications = {}
    for publication in author['publications']:
        pub_id = publication.get('author_pub_id')
        count = publication.get('num_citations')
        if not isinstance(pub_id, str) or not pub_id or type(count) is not int or count < 0:
            raise ValueError('Google Scholar returned an incomplete publication.')
        if pub_id in publications:
            raise ValueError(f'Google Scholar returned a duplicate publication: {pub_id}')
        publications[pub_id] = publication

    author = dict(author, publications=publications, updated=str(datetime.now(timezone.utc)))
    shield = {'schemaVersion': 1, 'label': 'citations', 'message': str(author['citedby'])}
    return {'gs_data.json': author, 'gs_data_shieldsio.json': shield}


def write_results(results, output_dir=Path('results')):
    # Serialize both files before replacing either; publishing only runs on success.
    encoded = {name: json.dumps(data, ensure_ascii=False) for name, data in results.items()}
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output_dir) as staging:
        for name, data in encoded.items():
            Path(staging, name).write_text(data, encoding='utf-8')
        for name in encoded:
            Path(staging, name).replace(output_dir / name)


def main():
    scholar_id = get_scholar_id()
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    logging.info('Fetching Google Scholar profile and citation data')
    try:
        results = prepare_results(fetch_author(scholar_id))
    except ScholarBlockedError as error:
        logging.error('%s No data was written. Try the other runner option in Run workflow.', error)
        return BLOCKED_EXIT_CODE
    write_results(results)
    author = results['gs_data.json']
    logging.info('Saved %s citations and %s publications', author['citedby'], len(author['publications']))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

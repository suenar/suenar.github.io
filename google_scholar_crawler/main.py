import json
import logging
from datetime import datetime, timezone
import os
from pathlib import Path
from tempfile import TemporaryDirectory


def get_scholar_id():
    scholar_id = os.environ.get('GOOGLE_SCHOLAR_ID', '').strip()
    if not scholar_id:
        raise SystemExit('GOOGLE_SCHOLAR_ID is missing. Set it in the repository Actions secrets.')
    return scholar_id


def fetch_author(scholar_id):
    from scholarly import scholarly
    from scholarly.data_types import AuthorSource

    scholarly.set_logger(True)
    scholarly.set_timeout(15)
    scholarly.set_retries(2)
    # search_author_id() already fetches the profile for 'basics'. Starting
    # with an unfilled Author lets fill() get all required sections in one visit.
    author = {
        'container_type': 'Author',
        'source': AuthorSource.AUTHOR_PROFILE_PAGE,
        'scholar_id': scholar_id,
        'filled': [],
    }
    try:
        return scholarly.fill(author, sections=['basics', 'indices', 'counts', 'publications'])
    except AttributeError as error:
        raise RuntimeError(
            'Google Scholar response is missing expected profile elements. '
            'It may be a blocked/incomplete page or a changed page layout.'
        ) from error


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
    results = prepare_results(fetch_author(scholar_id))
    write_results(results)
    author = results['gs_data.json']
    logging.info('Saved %s citations and %s publications', author['citedby'], len(author['publications']))


if __name__ == '__main__':
    main()

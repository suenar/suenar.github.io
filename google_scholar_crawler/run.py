"""Run the crawler with bounded attempts, including scholarly's internal waits."""

import logging
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

from main import get_scholar_id
from transport import BLOCKED_EXIT_CODE


def run_attempt(command, timeout):
    # Use a separate process group so a timed-out Selenium browser is stopped too.
    with subprocess.Popen(command, start_new_session=True) as process:
        try:
            return process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            logging.warning('Crawler exceeded %s seconds; stopping this attempt', timeout)
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
            return 124


def run_with_retries(command, attempts=3, timeout=120, backoff=30):
    # At most 3 * 120 + 30 + 60 = 450 seconds, below the job's 10-minute limit.
    for attempt in range(1, attempts + 1):
        logging.info('Google Scholar attempt %s/%s (limit: %ss)', attempt, attempts, timeout)
        status = run_attempt(command, timeout)
        if status == 0:
            return 0
        if status == BLOCKED_EXIT_CODE:
            logging.error('Google Scholar blocked this runner. Stopping without further retries; '
                          'the last published data remains unchanged.')
            return BLOCKED_EXIT_CODE
        logging.warning('Google Scholar attempt %s failed with exit code %s', attempt, status)
        if attempt < attempts:
            delay = backoff * attempt
            logging.info('Waiting %s seconds before retrying', delay)
            time.sleep(delay)

    logging.error('All Google Scholar attempts failed. Citation data will not be published. '
                  'Check the logs above for blocked requests, timeouts or parser errors.')
    return 1


def main():
    # Configuration errors should fail immediately, without retries or network access.
    get_scholar_id()
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    return run_with_retries([sys.executable, '-u', str(Path(__file__).with_name('main.py').resolve())])


if __name__ == '__main__':
    sys.exit(main())

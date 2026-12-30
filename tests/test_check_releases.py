"""Offline tests for scripts/check_releases.py: link and changelog parsing on the committed AER landing pages, and the
watch files' consistency. Nothing outside this computer is
asked: the stalling publisher is a server on localhost."""
import contextlib
import http.server
import io
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import check_releases
import build_support


class Trickle(http.server.BaseHTTPRequestHandler):
    """A publisher that answers, then sends a byte now and then for ever, so no single read times out."""

    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        with contextlib.suppress(OSError):
            while not self.server.stopped.wait(0.05):
                self.wfile.write(b'.')

    def log_message(self, *args):
        pass


class StalledPublisherTest(unittest.TestCase):
    """Intent: the monthly workflow was cancelled at 30 minutes on every scheduled run; it must finish and say what
    it could not check."""

    def test_run_finishes_and_reports_what_it_did_not_check(self):
        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Trickle)
        server.stopped = threading.Event()
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.addCleanup(server.stopped.set)
        base = f'http://127.0.0.1:{server.server_port}'
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            watch = Path(tmp) / 'watch.csv'
            watch.write_text('who,page_url,note\n' + ''.join(f'Ausgrid,{base}/{n},\n' for n in (1, 2, 3)))
            with mock.patch.multiple(check_releases, WATCH=str(watch), SEEN=str(Path(tmp) / 'seen.csv'),
                                     PAGE_LIMIT=0.5), \
                    mock.patch.dict(build_support.LANDING, clear=True), \
                    contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                started = time.monotonic()
                status = check_releases.main(['--no-files'])
                took = time.monotonic() - started
        self.assertLess(took, 5)
        self.assertEqual(status, 2)  # the workflow opens its issue on 2
        self.assertIn(f'{base}/2 (not checked: no complete answer', out.getvalue())
        self.assertIn(f'{base}/3 (not checked: 127.0.0.1:{server.server_port} stopped answering)', out.getvalue())


class CheckReleasesTest(unittest.TestCase):
    def test_landing_page_links_include_the_inventory_file(self):
        inventory = {r['source_url'] for r in check_releases.read_csv(ROOT / 'sources/inventory.csv')}
        for fy, (path, url, _) in build_support.LANDING.items():
            found = check_releases.links(url, (ROOT / path).read_bytes())
            self.assertTrue(found & inventory, f'{fy}: no inventory file among {sorted(found)}')
            self.assertTrue(all(not u.endswith(('.png', '.css', '.js')) for u in found))

    def test_committed_changelogs_are_all_registered(self):
        bodies = {url: (ROOT / path).read_bytes() for path, url, _ in build_support.LANDING.values()}
        self.assertEqual(check_releases.check_changelog(bodies), [])

    def test_unregistered_version_is_reported(self):
        url = 'https://www.aer.gov.au/documents/aer-2026-27-consolidated-stakeholder-report-20-may-2026'
        body = b'<p>On <strong>3 September</strong> we published version 6 with: updated prices.</p>'
        self.assertEqual(check_releases.check_changelog({url: body}), [('2026-27', 6, '3 September', url)])

    def test_document_links_are_filtered_and_resolved(self):
        body = (b'<a href="/system/files/2027-04/Report%202027%E2%80%9328.xlsx">x</a><a href="/about">y</a>'
                b'<a href="https://x.example/-/media/logo.png">z</a><a href="list.pdf?rev=1#p2">w</a>')
        self.assertEqual(check_releases.links('https://www.aer.gov.au/page/', body), {
            'https://www.aer.gov.au/system/files/2027-04/Report%202027%E2%80%9328.xlsx',
            'https://www.aer.gov.au/page/list.pdf?rev=1'})
        self.assertEqual(check_releases.fin_year('Report%202027%E2%80%9328.xlsx'), '2027-28')

    def test_watch_files_agree(self):
        watched = {r['page_url'] for r in check_releases.read_csv(ROOT / 'sources/watch.csv')}
        seen = {r['page_url'] for r in check_releases.read_csv(ROOT / 'sources/watch_seen.csv')}
        stray = {p for p in seen - watched if not check_releases.LANDING_RE.match(p)}
        self.assertEqual(stray, set(), 'pages in watch_seen.csv that sources/watch.csv no longer watches')


if __name__ == '__main__':
    unittest.main()

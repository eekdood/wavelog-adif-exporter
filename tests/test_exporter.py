from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import exporter as e


def record(call='W1AW', extra=''):
    return f'<CALL:{len(call)}>{call}<QSO_DATE:8>20261220<TIME_ON:4>1200{extra}<EOR>\n'


def page(number, records, total, more=False):
    return {'data': {'exported': len(records), 'adif': e.HEADER + ''.join(records) if records else None},
            'meta': {'page': number, 'count': len(records), 'total': total, 'has_more': more}}


class ExportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = patch.dict(os.environ, {'WAVELOG_URL': 'https://example.org/index.php',
                                         'WAVELOG_API_TOKEN': 'never-log-me',
                                         'EXPORT_FILENAME': 'wavelog.adi', 'EXPORT_MAX_AGE': '3600',
                                         'WAVELOG_STATION_IDS': ''})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.config = e.Config(self.tmp.name)

    def run_pages(self, *pages):
        with patch.object(e, 'fetch', side_effect=pages) as fetch:
            e.export(self.config)
        return fetch

    def test_paginated_full_export_and_one_header(self):
        fetch = self.run_pages(page(1, [record()], 2, True), page(2, [record('K1ABC')], 2))
        text = self.config.path.read_text()
        self.assertEqual(text.upper().count('<EOH>'), 1)
        self.assertEqual(e.adif_page(text)[2], 2)
        self.assertEqual([c.args[3] for c in fetch.call_args_list], [1, 2])
        # Each subsequent export starts from page one and picks up historical changes.
        self.run_pages(page(1, [record(extra='<LOTW_QSL_RCVD:1>Y')], 1))
        self.assertIn('<LOTW_QSL_RCVD:1>Y', self.config.path.read_text())
        self.assertEqual(e.adif_page(self.config.path.read_text())[2], 1)

    def test_publication_keeps_old_file_until_all_pages_validate(self):
        self.config.path.write_text('old complete export')
        def fetch(*args):
            self.assertEqual(self.config.path.read_text(), 'old complete export')
            number = args[3]
            return page(number, [record()], 2, number == 1)
        with patch.object(e, 'fetch', side_effect=fetch):
            e.export(self.config)
        self.assertEqual(e.adif_page(self.config.path.read_text())[2], 2)

    def test_empty_log_is_valid(self):
        self.run_pages(page(1, [], 0))
        self.assertEqual(e.adif_page(self.config.path.read_text())[2], 0)
        e.health(self.config)

    def test_failure_preserves_old_bytes_mtime_and_cleans_temp(self):
        self.config.path.write_text('previous')
        os.utime(self.config.path, (100, 100))
        bad = page(2, [record()], 2)
        bad['data']['adif'] = e.HEADER + '<CALL:100>short'
        for failure in (bad, e.ExportError('offline')):
            with self.subTest(failure=failure):
                with self.assertRaises(e.ExportError):
                    self.run_pages(page(1, [record()], 2, True), failure)
                self.assertEqual(self.config.path.read_text(), 'previous')
                self.assertEqual(self.config.path.stat().st_mtime, 100)
                self.assertEqual(list(Path(self.tmp.name).glob('.export-*')), [])

    def test_invalid_envelopes_never_publish(self):
        cases = [{}, {'data': None, 'meta': {}}, page(2, [], 0), page(1, [], 1, True),
                 page(1, [record()], 2), page(1, [record()], 1, True)]
        malformed = page(1, [record()], 1)
        malformed['data']['exported'] = 3
        cases.append(malformed)
        for payload in cases:
            with self.subTest(payload=payload), self.assertRaises(e.ExportError):
                self.run_pages(payload)
            self.assertFalse(self.config.path.exists())

    def test_changed_total_rejected(self):
        with self.assertRaises(e.ExportError):
            self.run_pages(page(1, [record()], 2, True), page(2, [record()], 3))

    def test_nonblocking_lock(self):
        with e.export_lock(self.config), patch.object(e, 'fetch') as fetch:
            with self.assertRaisesRegex(e.ExportError, 'Another export'):
                e.export(self.config)
            fetch.assert_not_called()

    def test_health_missing_stale_empty_future_fresh(self):
        with self.assertRaises(e.ExportError):
            e.health(self.config)
        self.config.path.write_text('')
        with self.assertRaises(e.ExportError):
            e.health(self.config)
        self.config.path.write_text(e.HEADER)
        for age in (3601, -120):
            os.utime(self.config.path, (time.time() - age,) * 2)
            with self.assertRaises(e.ExportError):
                e.health(self.config)
        os.utime(self.config.path, None)
        e.health(self.config)

    def test_token_validation(self):
        with patch.dict(os.environ, WAVELOG_API_TOKEN='  direct-token  '):
            self.assertEqual(self.config.api()[1], 'direct-token')
        for token in ('', '   ', 'bad\ntoken', 'bad\rtoken'):
            with self.subTest(token=token), patch.dict(os.environ, WAVELOG_API_TOKEN=token):
                with self.assertRaises(e.ExportError) as caught:
                    self.config.api()
                self.assertEqual(str(caught.exception), 'WAVELOG_API_TOKEN is missing or invalid')

    def test_filename_validation(self):
        for name in ('../bad.adi', '.hidden.adi', 'x.txt', 'a/b.adi'):
            with patch.dict(os.environ, EXPORT_FILENAME=name), self.assertRaises(e.ExportError):
                e.Config()

    def test_mock_http_contract_and_redaction(self):
        seen = []
        responses = [(200, page(1, [record()], 1)), (403, {'token': 'never-log-me'}),
                     (302, {}), (200, b'not json')]
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append((self.path, self.headers['Authorization']))
                code, body = responses.pop(0)
                self.send_response(code)
                self.send_header('Location', '/stolen')
                self.end_headers()
                self.wfile.write(body if isinstance(body, bytes) else json.dumps(body).encode())
            def log_message(self, *args):
                pass
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f'http://127.0.0.1:{server.server_port}/index.php/api/v2/qso'
        self.assertEqual(e.fetch(url, 'never-log-me', '1,2', 1)['data']['exported'], 1)
        for _ in range(3):
            with self.assertRaises(e.ExportError) as caught:
                e.fetch(url, 'never-log-me', '', 1)
            self.assertNotIn('never-log-me', str(caught.exception))
        self.assertEqual(len(seen), 4)  # redirect was not followed
        self.assertEqual(seen[0], ('/index.php/api/v2/qso?format=adif&page=1&per_page=1000&station_id=1%2C2',
                                   'Bearer never-log-me'))
        self.assertNotIn('since_id', seen[0][0])


class ParserTests(unittest.TestCase):
    def test_values_can_contain_delimiters(self):
        value = '<EOH><EOR> and café'
        text = e.HEADER + record(extra=f'<COMMENT:{len(value)}>{value}')
        self.assertEqual(e.adif_page(text)[2], 1)

    def test_reject_corruption(self):
        for text in ('<CALL:4>W1AW<EOR>', e.HEADER + '<CALL:99>x', e.HEADER + '<CALL:4>W1AW',
                     e.HEADER + e.HEADER, e.HEADER + '<EOR>', e.HEADER + record() + 'junk'):
            with self.subTest(text=text), self.assertRaises(e.ExportError):
                e.adif_page(text)

    def test_cron(self):
        now = datetime(2026, 12, 20, 12, 15, tzinfo=timezone.utc)  # Sunday
        self.assertTrue(e.Cron('*/15 * * * *').matches(now))
        self.assertFalse(e.Cron('0 * * * *').matches(now))
        self.assertTrue(e.Cron('0,15 10-14 * 12 7').matches(now))
        self.assertTrue(e.Cron('15 12 1 * 0').matches(now))  # DOM/DOW OR
        self.assertFalse(e.Cron('15 12 * * 1').matches(now))
        for invalid in ('* * * *', '60 * * * *', '*/0 * * * *', '* * * JAN *'):
            with self.subTest(invalid=invalid), self.assertRaises(e.ExportError):
                e.Cron(invalid)

    def test_daemon_exports_immediately_and_continues_after_failure(self):
        config = object()
        event = unittest.mock.Mock()
        event.wait.side_effect = [False, True]
        # Initial job fails, then next scheduled UTC minute succeeds.
        with patch.object(e.threading, 'Event', return_value=event), patch.object(e.signal, 'signal'), \
             patch.object(e.time, 'time', side_effect=[0, 60]), \
             patch.object(e, 'export', side_effect=[e.ExportError('offline'), None]) as export, \
             patch.dict(os.environ, EXPORT_SCHEDULE='* * * * *'):
            e.daemon(config)
        self.assertEqual(export.call_count, 2)


if __name__ == '__main__':
    unittest.main()

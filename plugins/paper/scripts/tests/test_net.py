import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

from paperlib import net  # noqa: E402
from paperlib.core import PaperError  # noqa: E402


class ThrottleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.env = patch.dict(os.environ, {'XDG_CACHE_HOME': self.temp.name}, clear=False)
        self.env.start()
        self.addCleanup(self.env.stop)
        os.environ.pop('PAPER_NO_THROTTLE', None)

    def test_persists_last_request_time_across_calls(self):
        # call 1 (empty state): one time.time() read, no sleep (elapsed looks huge since last=0)
        # call 2: one read for "now", a sleep, then one more read for the post-sleep timestamp
        with patch('paperlib.net.time.sleep') as sleep_mock, \
             patch('paperlib.net.time.time', side_effect=[1000.0, 1000.2, 1003.3]):
            net.wait_for_host('arxiv.org')
            state = json.loads(net.throttle_path().read_text())
            self.assertAlmostEqual(state['arxiv'], 1000.0)
            net.wait_for_host('arxiv.org')
            sleep_mock.assert_called_once()
            waited = sleep_mock.call_args[0][0]
            self.assertAlmostEqual(waited, 3.1 - 0.2, places=3)
            state = json.loads(net.throttle_path().read_text())
            self.assertAlmostEqual(state['arxiv'], 1003.3)

    def test_arxiv_org_and_export_arxiv_org_share_one_bucket(self):
        with patch('paperlib.net.time.sleep') as sleep_mock, \
             patch('paperlib.net.time.time', side_effect=[1000.0, 1000.1, 1003.2]):
            net.wait_for_host('arxiv.org')
            net.wait_for_host('export.arxiv.org')
            sleep_mock.assert_called_once()
            self.assertAlmostEqual(sleep_mock.call_args[0][0], 3.1 - 0.1, places=3)

    def test_unknown_host_is_not_throttled(self):
        with patch('paperlib.net.time.sleep') as sleep_mock:
            net.wait_for_host('example.com')
            sleep_mock.assert_not_called()
        self.assertFalse(net.throttle_path().exists())


class RetryAndRateLimitTests(unittest.TestCase):
    def setUp(self):
        os.environ['PAPER_NO_THROTTLE'] = '1'
        self.addCleanup(os.environ.pop, 'PAPER_NO_THROTTLE', None)

    def test_429_then_success(self):
        transport = net.FixtureTransport(mapping={'https://example.com/a': [(429, b''), (200, b'ok')]})
        with patch('paperlib.net.time.sleep'):
            resp = net.fetch('https://example.com/a', transport=transport)
        self.assertEqual(resp.body, b'ok')
        self.assertEqual(len(transport.calls), 2)

    def test_429_exhausted_raises_rate_limited(self):
        transport = net.FixtureTransport(mapping={'https://example.com/b': [(429, b''), (429, b''), (429, b'')]})
        with patch('paperlib.net.time.sleep'):
            with self.assertRaises(PaperError) as cm:
                net.fetch('https://example.com/b', transport=transport, retries=3)
        self.assertEqual(cm.exception.code, 'RATE_LIMITED')

    def test_404_raises_network_error(self):
        transport = net.FixtureTransport(mapping={'https://example.com/c': (404, b'nope')})
        with self.assertRaises(PaperError) as cm:
            net.fetch('https://example.com/c', transport=transport)
        self.assertEqual(cm.exception.code, 'NETWORK_ERROR')

    def test_connection_failure_raises_network_error(self):
        class BrokenTransport:
            def request(self, url, headers=None, timeout=20, max_bytes=None, allowed_hosts=None):
                raise OSError('connection refused')
        with self.assertRaises(PaperError) as cm:
            net.fetch('https://example.com/d', transport=BrokenTransport())
        self.assertEqual(cm.exception.code, 'NETWORK_ERROR')

    def test_offline_never_touches_network(self):
        class ExplodingTransport:
            def request(self, *a, **k):
                raise AssertionError('should never be called while offline')
        with self.assertRaises(PaperError) as cm:
            net.fetch('https://example.com/e', transport=ExplodingTransport(), offline=True)
        self.assertEqual(cm.exception.code, 'NETWORK_ERROR')

    def test_user_agent_includes_email(self):
        self.assertIn('mailto:me@example.com', net.user_agent('me@example.com'))
        self.assertNotIn('mailto', net.user_agent(None))

    def test_oversized_response_raises_extraction_failed(self):
        transport = net.FixtureTransport(mapping={'https://example.com/big': b'x' * 2000})
        with self.assertRaises(PaperError) as cm:
            net.fetch('https://example.com/big', transport=transport, max_bytes=1000)
        self.assertEqual(cm.exception.code, 'EXTRACTION_FAILED')

    def test_response_under_cap_is_not_rejected(self):
        transport = net.FixtureTransport(mapping={'https://example.com/small': b'ok'})
        resp = net.fetch('https://example.com/small', transport=transport, max_bytes=1000)
        self.assertEqual(resp.body, b'ok')

    def test_allowed_hosts_blocks_disallowed_host(self):
        transport = net.FixtureTransport(mapping={'https://evil.example.com/x': b'nope'})
        with self.assertRaises(PaperError) as cm:
            net.fetch('https://evil.example.com/x', transport=transport, allowed_hosts=net.ARXIV_HOST_RE)
        self.assertEqual(cm.exception.code, 'NETWORK_ERROR')
        self.assertEqual(transport.calls, [])  # blocked before ever reaching the transport

    def test_allowed_hosts_blocks_non_https(self):
        transport = net.FixtureTransport(mapping={'http://arxiv.org/x': b'nope'})
        with self.assertRaises(PaperError):
            net.fetch('http://arxiv.org/x', transport=transport, allowed_hosts=net.ARXIV_HOST_RE)

    def test_allowed_hosts_permits_arxiv_subdomains(self):
        transport = net.FixtureTransport(mapping={'https://export.arxiv.org/x': b'ok'})
        resp = net.fetch('https://export.arxiv.org/x', transport=transport, allowed_hosts=net.ARXIV_HOST_RE)
        self.assertEqual(resp.body, b'ok')


class CrossProcessLockTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.env = patch.dict(os.environ, {'XDG_CACHE_HOME': self.temp.name}, clear=False)
        self.env.start()
        self.addCleanup(self.env.stop)
        os.environ.pop('PAPER_NO_THROTTLE', None)

    def test_concurrent_fetches_to_arxiv_hosts_never_overlap(self):
        import threading
        import time as time_mod

        intervals = []
        lock = threading.Lock()

        class SlowTransport:
            def request(self, url, headers=None, timeout=20, max_bytes=None, allowed_hosts=None):
                start = time_mod.monotonic()
                time_mod.sleep(0.05)  # simulate an in-flight request
                end = time_mod.monotonic()
                with lock:
                    intervals.append((start, end))
                return net.Response(200, {}, b'ok')

        transport = SlowTransport()
        with patch.object(net, 'THROTTLE_SECONDS', {**net.THROTTLE_SECONDS, 'arxiv': 0}):
            threads = [threading.Thread(target=net.fetch, args=(url,),
                                         kwargs={'transport': transport, 'retries': 1})
                       for url in ('https://arxiv.org/abs/1', 'https://export.arxiv.org/abs/2')]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=5)

        self.assertEqual(len(intervals), 2)
        (s0, e0), (s1, e1) = sorted(intervals)
        self.assertGreaterEqual(s1, e0, 'the two requests overlapped despite the shared lock')


if __name__ == '__main__':
    unittest.main()

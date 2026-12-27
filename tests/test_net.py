"""Боевой http: транспорт urllib подменён в памяти (http.client.HTTPConnection), соединений и потоков нет."""
import http.client
import io
import json
import os
import socket
import unittest
from unittest import mock

import net

PROXY_VARS = ('http_proxy', 'https_proxy', 'HTTP_PROXY', 'HTTPS_PROXY', 'all_proxy', 'ALL_PROXY', 'no_proxy', 'NO_PROXY')
REAL_RESPONSE = http.client.HTTPResponse
BASE = 'http://a.test'


class FakeSock:
    def __init__(self, raw):
        self.raw = raw

    def makefile(self, *args, **kwargs):
        return io.BytesIO(self.raw)

    def close(self):
        pass


def answer(status, body=b'', **headers):
    return status, dict((k.replace('_', '-'), v) for k, v in headers.items()), body


class Wire:
    """Подставной http.client.HTTPConnection: запросы пишутся в calls, ответ выдаёт route(call)."""

    debuglevel = 0   # urllib читает его у класса соединения
    _get_content_length = staticmethod(http.client.HTTPConnection._get_content_length)

    def __init__(self, route):
        self.route, self.calls = route, []

    def __call__(self, host, port=None, timeout=None, **kw):
        wire, conn = self, mock.MagicMock()
        conn.sock = None

        def request(method, selector, body=None, headers=None, **_):
            call = {'host': host, 'method': method, 'selector': selector, 'timeout': timeout, 'body': body,
                    'headers': dict((k.lower(), v) for k, v in (headers or {}).items())}
            wire.calls.append(call)
            conn.reply = wire.route(call)

        def getresponse():
            status, headers, body = conn.reply
            head = 'HTTP/1.1 %d X\r\n' % status + ''.join('%s: %s\r\n' % kv for kv in headers.items())
            raw = head.encode() + ('Content-Length: %d\r\n\r\n' % len(body)).encode() + body
            resp = REAL_RESPONSE(FakeSock(raw))
            resp.begin()
            return resp

        conn.request, conn.getresponse = request, getresponse
        return conn


def echo(call):
    seen = {'method': call['method'], 'auth': call['headers'].get('authorization'), 'ua': call['headers'].get('user-agent'),
            'body': (call['body'] or b'').decode(), 'ctype': call['headers'].get('content-type'), 'host': call['host']}
    return answer(200, json.dumps(seen).encode())


def route(call):
    path = call['selector']
    if path.startswith('/repos/o/r'):
        path = path[len('/repos/o/r'):] or '/'
    if path == '/ok':
        return answer(200, b'{"ok":true}', X_Test='1', Set_Cookie='a=1')
    if path in ('/e404', '/e500'):
        return answer(int(path[2:]), b'{"message":"no"}')
    if path == '/echo':
        return echo(call)
    if path == '/same':
        return answer(302, Location='/repos/o/r/echo')
    if path == '/leave':
        return answer(302, Location='/echo')
    if path == '/other-port':
        return answer(302, Location='http://a.test:8081/echo')
    if path == '/foreign':
        return answer(302, Location='http://other.test/echo')
    if path == '/see-other':
        return answer(303, Location='/echo')
    if path == '/keep':
        return answer(307, Location='/echo')
    if path == '/loop':
        return answer(302, Location='/loop')
    if path == '/slow':
        raise socket.timeout('timed out')
    if path == '/down':
        raise ConnectionRefusedError('connect to http://a.test/bot123:TOPSECRET/getUpdates')
    if path == '/huge':
        return answer(200, b'x' * 64)
    if path.startswith('http://'):   # запрос через прокси
        return answer(200, json.dumps({'via_proxy': path, 'host': call['host']}).encode())
    return answer(404)


class NetTest(unittest.TestCase):
    def setUp(self):
        clean = dict((k, v) for k, v in os.environ.items() if k not in PROXY_VARS)
        self.wire = Wire(route)
        for patch in (mock.patch.dict(os.environ, clean, clear=True),
                      mock.patch.object(http.client, 'HTTPConnection', self.wire)):
            patch.start()
            self.addCleanup(patch.stop)
        self.http = net.make_http(hosts={'a.test', 'example.test'}, schemes=('http',))

    def test_ok_lowercase_headers_and_errors_are_plain_answers(self):
        status, headers, body = self.http('GET', BASE + '/ok')
        self.assertEqual((status, body), (200, b'{"ok":true}'))
        self.assertEqual(headers['x-test'], '1')
        for code in (404, 500):
            status, _, body = self.http('GET', BASE + '/e%d' % code)
            self.assertEqual((status, body), (code, b'{"message":"no"}'))

    def test_user_agent_post_body_and_headers(self):
        _, _, raw = self.http('POST', BASE + '/echo', {'Content-Type': 'application/json'}, b'{"a":1}')
        seen = json.loads(raw)
        self.assertEqual((seen['method'], seen['body'], seen['ctype']), ('POST', '{"a":1}', 'application/json'))
        self.assertTrue(seen['ua'])
        _, _, raw = self.http('GET', BASE + '/echo', {'User-Agent': 'mine/1'})
        self.assertEqual(json.loads(raw)['ua'], 'mine/1')

    def test_redirect_inside_same_scope_keeps_authorization(self):
        base = BASE + '/repos/o/r'
        _, _, raw = self.http('GET', base + '/same', {'Authorization': 'Bearer SECRET'})
        self.assertEqual(json.loads(raw)['auth'], 'Bearer SECRET')
        _, _, raw = self.http('GET', base + '/leave', {'Authorization': 'Bearer SECRET'})
        self.assertIsNone(json.loads(raw)['auth'], 'вышли за пределы /repos/o/r')

    def test_redirect_to_other_origin_drops_authorization(self):
        _, _, raw = self.http('GET', BASE + '/other-port', {'Authorization': 'Bearer SECRET'})
        seen = json.loads(raw)
        self.assertEqual((seen['auth'], seen['method'], seen['host']), (None, 'GET', 'a.test:8081'))

    def test_redirect_to_unlisted_host_is_not_followed(self):
        status, headers, _ = self.http('GET', BASE + '/foreign', {'Authorization': 'Bearer SECRET'})
        self.assertEqual(status, 302)
        self.assertIn('other.test', headers['location'])
        self.assertEqual(len(self.wire.calls), 1)

    def test_redirect_methods(self):
        seen = json.loads(self.http('POST', BASE + '/see-other', {'Content-Type': 'text/plain'}, b'data')[2])
        self.assertEqual((seen['method'], seen['body'], seen['ctype']), ('GET', '', None))
        seen = json.loads(self.http('POST', BASE + '/keep', None, b'data')[2])
        self.assertEqual((seen['method'], seen['body']), ('POST', 'data'))

    def test_redirect_loop_fails(self):
        with self.assertRaises(OSError):
            self.http('GET', BASE + '/loop')
        self.assertEqual(len(self.wire.calls), net.MAX_REDIRECTS + 1)

    def test_timeout_is_oserror_and_is_passed_on(self):
        with self.assertRaises(OSError):
            self.http('GET', BASE + '/slow', timeout=0.3)
        self.assertEqual(self.wire.calls[0]['timeout'], 0.3)

    def test_network_failure_text_has_no_address(self):
        with self.assertRaises(OSError) as ctx:
            self.http('GET', BASE + '/down')
        for text in ('TOPSECRET', 'a.test', 'http://'):
            self.assertNotIn(text, str(ctx.exception))

    def test_bad_url_text_has_no_address(self):
        with mock.patch.object(http.client, 'HTTPConnection', REAL_CONNECTION), self.assertRaises(OSError) as ctx:
            self.http('GET', 'http://a.test:99999/bot123:TOPSECRET/x')   # порт неверный: ошибка до всякого соединения
        self.assertNotIn('TOPSECRET', str(ctx.exception))

    def test_body_limit(self):
        with mock.patch.object(net, 'MAX_BODY', 10), self.assertRaises(OSError):
            self.http('GET', BASE + '/huge')
        with mock.patch.object(net, 'MAX_BODY', 64):
            self.assertEqual(len(self.http('GET', BASE + '/huge')[2]), 64)

    def test_proxy_comes_from_environment(self):
        with mock.patch.dict(os.environ, {'http_proxy': 'http://proxy.test:3128'}):
            status, _, raw = self.http('GET', 'http://example.test/models')
        self.assertEqual(status, 200)
        seen = json.loads(raw)
        self.assertEqual((seen['via_proxy'], seen['host']), ('http://example.test/models', 'proxy.test:3128'))
        self.assertEqual(json.loads(self.http('GET', BASE + '/echo')[2])['host'], 'a.test', 'без прокси — напрямую')

    def test_default_http_only_knows_listed_https_hosts(self):
        for url in ('https://example.com/', 'http://api.github.com/', 'https://api.github.com.evil.test/', 'file:///etc/passwd'):
            with self.subTest(url), self.assertRaises(OSError):
                net.http('GET', url)
        self.assertEqual(self.wire.calls, [])

    def test_default_hosts_match_spec(self):
        self.assertEqual(set(net.ALLOWED_HOSTS), {'api.github.com', 'github.com', 'openrouter.ai', 'api.telegram.org'})


REAL_CONNECTION = http.client.HTTPConnection


if __name__ == '__main__':
    unittest.main()

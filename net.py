"""Боевой http на urllib.

Прокси берутся из окружения (http_proxy, https_proxy, no_proxy). 4xx/5xx возвращаются как обычный ответ,
сетевой сбой — OSError без адреса в тексте (адрес Telegram содержит токен). Перенаправления выполняются здесь
же и только на разрешённые хосты; Authorization на другой адрес не уходит.
"""
import re
import urllib.error
import urllib.request
from http.client import HTTPException
from urllib.parse import urljoin, urlsplit

ALLOWED_HOSTS = frozenset({'api.github.com', 'github.com', 'openrouter.ai', 'api.telegram.org'})
MAX_BODY = 20 * 1024 * 1024
MAX_REDIRECTS = 5
REDIRECTS = (301, 302, 303, 307, 308)
DROP_ON_MOVE = ('authorization', 'cookie')
DROP_ON_GET = ('content-type', 'content-length')


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _origin(parts):
    port = parts.port or (443 if parts.scheme == 'https' else 80)
    return parts.scheme, (parts.hostname or '').lower(), port


def _same_scope(a, b):
    """Тот же источник и те же два первых сегмента пути (/repos/владелец/…)."""
    return _origin(a) == _origin(b) and a.path.lower().split('/')[:4] == b.path.lower().split('/')[:4]


def _failure(exc):
    reason = getattr(exc, 'reason', exc)
    text = '%s: %s' % (type(exc).__name__, reason if isinstance(reason, str) else type(reason).__name__)
    return OSError(re.sub(r'\S*://\S*', '<адрес>', text)[:200])


def _once(method, url, headers, body, timeout):
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    opener = urllib.request.build_opener(_NoRedirect)   # прокси читаются из окружения при каждом вызове
    try:
        try:
            response = opener.open(request, timeout=timeout)
        except urllib.error.HTTPError as err:
            response = err
        with response:
            data = response.read(MAX_BODY + 1)
            status, heads = response.code, response.headers
    except (OSError, HTTPException) as exc:
        raise _failure(exc) from None
    except ValueError as exc:
        raise OSError('неверный запрос: %s' % type(exc).__name__) from None
    if len(data) > MAX_BODY:
        raise OSError('ответ слишком большой')
    out = {}
    for key, value in heads.items():
        key = key.lower()
        out[key] = out[key] + ', ' + value if key in out else value
    return status, out, data


def make_http(hosts=ALLOWED_HOSTS, schemes=('https',)):
    def http(method, url, headers=None, body=None, timeout=30):
        method = method.upper()
        headers = dict((str(k), str(v)) for k, v in (headers or {}).items())
        if not any(k.lower() == 'user-agent' for k in headers):
            headers['User-Agent'] = 'ai-radar/1.0'
        body = None if body is None else bytes(body)

        def allowed(parts):
            return parts.scheme in schemes and (parts.hostname or '').lower() in hosts

        def without(names):
            return dict((k, v) for k, v in headers.items() if k.lower() not in names)

        if not allowed(urlsplit(url)):
            raise OSError('адрес вне списка')
        for _ in range(MAX_REDIRECTS + 1):
            status, answer, data = _once(method, url, headers, body, timeout)
            target = answer.get('location')
            if status not in REDIRECTS or not target:
                return status, answer, data
            new = urljoin(url, target)
            if not allowed(urlsplit(new)):
                return status, answer, data
            if status == 303 or (status in (301, 302) and method == 'POST'):
                method, body = 'GET', None
                headers = without(DROP_ON_GET)
            if not _same_scope(urlsplit(url), urlsplit(new)):
                headers = without(DROP_ON_MOVE)
            url = new
        raise OSError('слишком много перенаправлений')
    return http


http = make_http()

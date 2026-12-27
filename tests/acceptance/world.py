"""Подставной мир для приёмки: GitHub (данные и Git Data API), OpenRouter и Telegram в памяти, без сети.

Ответы источников записаны 25.12.2026 с настоящих адресов и сокращены (data/*.json).
"""
import base64
import copy
import hashlib
import json
import re
import unittest
from datetime import datetime, timedelta, timezone
from email.parser import BytesParser
from html.parser import HTMLParser
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, unquote, urlsplit

DATA = Path(__file__).parent / 'data'
UTC = timezone.utc
NOW = datetime(2026, 12, 25, 21, 0, tzinfo=UTC)
OWNER = 700100200
BOT_TOKEN = '987654:TEST-bot-token-not-real'
GH_TOKEN = 'ghtest_not_a_real_token'
PUB = 'artemoffm8/ai-radar'
BRANCH = 'gh-pages'
LINK = 'https://artemoffm8.github.io/ai-radar/'
HOSTS = {'api.github.com', 'github.com', 'openrouter.ai', 'api.telegram.org'}
PROJECTS = [
    'NousResearch/hermes-agent', 'anthropics/claude-code', 'openai/codex', 'ollama/ollama', 'ggml-org/llama.cpp',
    'modelcontextprotocol/python-sdk', 'modelcontextprotocol/swift-sdk', 'swiftlang/swift', 'ml-explore/mlx-swift',
    'pointfreeco/swift-composable-architecture', 'astral-sh/uv', 'aiogram/aiogram']


def iso(t):
    return t.astimezone(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')


def at(day, hour=0, minute=0, second=0):
    """Момент декабря 2026 (day может выходить за 31)."""
    return datetime(2026, 12, 1, hour, minute, second, tzinfo=UTC) + timedelta(days=day - 1)


class World:
    def __init__(self):
        gh = json.loads((DATA / 'github.json').read_text(encoding='utf-8'))
        self.stars = {i['full_name']: i['stargazers_count'] for i in gh['search']['items']}
        self.latest, self.atom = gh['latest'], gh['atom']
        self.models = json.loads((DATA / 'models.json').read_text(encoding='utf-8'))['data']
        self.hidden_from_search = set()   # проекты, которых нет в ответе поиска
        self.down = set()                 # 'search', 'repos', 'latest', 'atom', 'models', 'telegram', 'pub', 'pub-read', 'pub-write'
        self.net_error = False            # отказ сетью (OSError) вместо 503
        self.limited = set()              # 'core', 'search': лимит исчерпан
        self.models_raw = None            # сырое тело ответа OpenRouter вместо обычного
        self.requests, self.violations = [], []
        self.messages, self.documents = [], []
        self.before_ref = []              # действия «чужого коммита» перед обновлением или созданием ref
        self.ref_writes = 0
        self.blobs, self.trees, self.commits, self.refs = {}, {}, {}, {}
        self.refs['main'] = self.commit({'README.md': b'# ai-radar\n'}, [])
        self.main = self.refs['main']

    # --- git ---
    @staticmethod
    def sha(kind, value):
        return hashlib.sha1((kind + repr(value)).encode()).hexdigest()

    def put_blob(self, data):
        s = self.sha('blob', data)
        self.blobs[s] = data
        return s

    def put_tree(self, files):
        s = self.sha('tree', sorted(files.items()))
        self.trees[s] = dict(files)
        return s

    def put_commit(self, tree, parents, author=None, committer=None, message='чужой коммит'):
        s = self.sha('commit', (tree, parents, message, len(self.commits)))
        self.commits[s] = {'tree': tree, 'parents': list(parents), 'author': author, 'committer': committer, 'message': message}
        return s

    def commit(self, files, parents, **kw):
        return self.put_commit(self.put_tree({p: self.put_blob(d) for p, d in files.items()}), parents, **kw)

    def files(self, ref=BRANCH):
        return {p: self.blobs[b] for p, b in self.trees[self.commits[self.refs[ref]]['tree']].items()}

    def history(self):
        return json.loads(self.files()['history.json'])

    def seed(self, history, **extra):
        """Готовая ветка gh-pages с историей (dict или сырые bytes)."""
        raw = history if isinstance(history, bytes) else json.dumps(history).encode()
        files = {'index.html': b'<!doctype html>old', 'history.json': raw, '.nojekyll': b''}
        files.update(extra.get('files', {}))
        self.refs[BRANCH] = self.commit(files, [self.refs[BRANCH]] if BRANCH in self.refs else [])
        return self.refs[BRANCH]

    def descends(self, child, ancestor):
        todo, seen = [child], set()
        while todo:
            c = todo.pop()
            if c == ancestor:
                return True
            if c not in seen and c in self.commits:
                seen.add(c)
                todo += self.commits[c]['parents']
        return False

    # --- транспорт ---
    def http(self, method, url, headers=None, body=None, timeout=30, **_):
        u = urlsplit(url)
        headers = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
        self.requests.append((method, url))
        if u.scheme != 'https' or u.hostname not in HOSTS:
            self.violations.append('чужой адрес: %s' % u.hostname)
            raise OSError('адрес вне списка')
        if body is not None and not isinstance(body, (bytes, bytearray)):
            self.violations.append('body не bytes')
        own = u.hostname == 'api.github.com' and u.path.lower().startswith('/repos/' + PUB)
        blob = url + repr(sorted(headers.items())) + repr(body)
        if GH_TOKEN in blob and not (own and GH_TOKEN in headers.get('authorization', '') and GH_TOKEN not in url + repr(body)):
            self.violations.append('GITHUB_TOKEN ушёл не туда: %s %s' % (method, u.path))
        if BOT_TOKEN in blob and u.hostname != 'api.telegram.org':
            self.violations.append('BOT_TOKEN ушёл не в Telegram')
        if u.hostname != 'api.telegram.org' and not headers.get('user-agent'):
            self.violations.append('нет User-Agent: %s' % url)
        if u.hostname == 'api.telegram.org':
            return self.telegram(u, headers, bytes(body or b''), url)
        if own:
            if GH_TOKEN not in headers.get('authorization', ''):
                self.violations.append('запрос к своему репозиторию без токена: %s %s' % (method, u.path))
            return self.publish_api(method, u, bytes(body or b''))
        if method != 'GET':
            self.violations.append('запись к чужому адресу: %s %s' % (method, url))
            return self.reply(405, {})
        return self.source(u)

    @staticmethod
    def reply(status, data, **headers):
        raw = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode()
        return status, {'content-type': 'application/json', **{k.replace('_', '-'): v for k, v in headers.items()}}, raw

    def fail(self):
        if self.net_error:
            raise OSError('сеть недоступна')
        return self.reply(503, {'message': 'Service Unavailable'})

    def limit(self, resource):
        return self.reply(403, {'message': 'API rate limit exceeded'}, x_ratelimit_limit='60', x_ratelimit_remaining='0',
                          x_ratelimit_resource=resource, x_ratelimit_reset=str(int(NOW.timestamp()) + 1800))

    def name(self, wanted):
        return next((n for n in self.stars if n.lower() == wanted.lower()), None)

    def repo_json(self, n):
        return {'full_name': n, 'stargazers_count': self.stars[n], 'html_url': 'https://github.com/' + n}

    def source(self, u):
        path = unquote(u.path)
        if u.hostname == 'openrouter.ai':
            if path != '/api/v1/models':
                self.violations.append('чужой путь openrouter.ai: ' + path)
                return self.reply(404, {})
            if 'models' in self.down:
                return self.fail()
            return self.reply(200, self.models_raw if self.models_raw is not None else {'data': self.models})
        if u.hostname == 'github.com':
            m = re.fullmatch(r'/([^/]+/[^/]+)/releases\.atom', path)
            if not m:
                self.violations.append('чужой путь github.com: ' + path)
                return self.reply(404, b'')
            if 'atom' in self.down:
                return self.fail()
            n = self.name(m[1])
            return self.reply(200, self.atom[n].encode()) if n else self.reply(404, b'')
        if path == '/search/repositories':
            if 'search' in self.limited:
                return self.limit('search')
            if 'search' in self.down:
                return self.fail()
            q = parse_qs(u.query).get('q', [''])[0]
            names = [self.name(w[5:]) for w in q.split() if w.startswith('repo:')]
            items = [self.repo_json(n) for n in names if n and n not in self.hidden_from_search]
            return self.reply(200, {'total_count': len(items), 'incomplete_results': False, 'items': items})
        m = re.fullmatch(r'/repos/([^/]+/[^/]+)(/releases/latest)?', path)
        if not m:
            self.violations.append('чужой путь api.github.com: ' + path)
            return self.reply(404, {})
        if 'core' in self.limited:
            return self.limit('core')
        n = self.name(m[1])
        if ('latest' if m[2] else 'repos') in self.down or n in self.down:
            return self.fail()
        if m[2]:
            return self.reply(200, self.latest[n]) if n and self.latest.get(n) else self.reply(404, {'message': 'Not Found'})
        return self.reply(200, self.repo_json(n)) if n else self.reply(404, {'message': 'Not Found'})

    def publish_api(self, method, u, body):
        path = unquote(u.path)[len('/repos/' + PUB):].strip('/')
        q = parse_qs(u.query)
        if 'pub' in self.down or ('pub-read' in self.down and method == 'GET') or ('pub-write' in self.down and method != 'GET'):
            return self.fail()
        nope = self.reply(404, {'message': 'Not Found'})
        if method == 'GET':
            if not path:
                return self.reply(200, {'full_name': 'artemoffM8/ai-radar', 'default_branch': 'main', 'private': False})
            m = re.fullmatch(r'git/(?:ref|refs|matching-refs)/heads/([^/]+)', path)
            if m:
                s = self.refs.get(m[1])
                ref = {'ref': 'refs/heads/' + m[1], 'object': {'type': 'commit', 'sha': s}}
                if 'matching-refs' in path:
                    return self.reply(200, [ref] if s else [])
                return self.reply(200, ref) if s else nope
            m = re.fullmatch(r'branches/([^/]+)', path)
            if m:
                s = self.refs.get(m[1])
                return self.reply(200, {'name': m[1], 'commit': {'sha': s, 'commit': {'tree': {'sha': self.commits[s]['tree']}}}}) if s else nope
            m = re.fullmatch(r'(git/)?commits/([^/]+)', path)
            if m:
                s = self.refs.get(m[2], m[2])
                if s not in self.commits:
                    return nope
                c = self.commits[s]
                core = {'sha': s, 'tree': {'sha': c['tree']}, 'message': c['message'], 'parents': [{'sha': p} for p in c['parents']]}
                return self.reply(200, core if m[1] else {'sha': s, 'commit': core, 'parents': core['parents']})
            m = re.fullmatch(r'git/trees/([^/]+)', path)
            if m:
                s = self.refs.get(m[1], m[1])
                s = self.commits[s]['tree'] if s in self.commits else s
                if s not in self.trees:
                    return nope
                return self.reply(200, {'sha': s, 'truncated': False, 'tree': [
                    {'path': p, 'mode': '100644', 'type': 'blob', 'sha': b, 'size': len(self.blobs[b])} for p, b in self.trees[s].items()]})
            m = re.fullmatch(r'git/blobs/([^/]+)', path)
            if m and m[1] in self.blobs:
                return self.reply(200, {'sha': m[1], 'encoding': 'base64', 'size': len(self.blobs[m[1]]),
                                        'content': base64.encodebytes(self.blobs[m[1]]).decode()})
            m = re.fullmatch(r'contents/(.+)', path)
            if m:
                ref = q.get('ref', ['main'])[0].removeprefix('refs/heads/')
                s = self.refs.get(ref, ref)
                b = self.trees[self.commits[s]['tree']].get(m[1]) if s in self.commits else None
                return self.reply(200, {'type': 'file', 'path': m[1], 'sha': b, 'encoding': 'base64', 'size': len(self.blobs[b]),
                                        'content': base64.encodebytes(self.blobs[b]).decode()}) if b else nope
            return nope
        data = json.loads(body or b'{}')
        if data.get('force'):
            self.violations.append('force')
        if method == 'POST' and path == 'git/blobs':
            raw = base64.b64decode(data['content']) if data.get('encoding') == 'base64' else data['content'].encode()
            return self.reply(201, {'sha': self.put_blob(raw)})
        if method == 'POST' and path == 'git/trees':
            base = data.get('base_tree')
            base = self.commits[base]['tree'] if base in self.commits else base
            if base and base not in self.trees:
                return self.reply(422, {'message': 'base_tree not found'})
            files = dict(self.trees.get(base, {}))
            for e in data['tree']:
                if 'content' in e:
                    files[e['path']] = self.put_blob(e['content'].encode())
                elif e.get('sha') is None:
                    files.pop(e['path'], None)
                elif e['sha'] in self.blobs:
                    files[e['path']] = e['sha']
                else:
                    return self.reply(422, {'message': 'blob not found'})
            return self.reply(201, {'sha': self.put_tree(files)})
        if method == 'POST' and path == 'git/commits':
            if data['tree'] not in self.trees or any(p not in self.commits for p in data.get('parents', [])):
                return self.reply(422, {'message': 'not found'})
            author = data.get('author')
            s = self.put_commit(data['tree'], data.get('parents', []), author, data.get('committer') or author, data['message'])
            return self.reply(201, {'sha': s})
        m = re.fullmatch(r'git/refs/heads/([^/]+)', path)
        create = method == 'POST' and path == 'git/refs'
        if create or (method == 'PATCH' and m):
            branch = data['ref'].removeprefix('refs/heads/') if create else m[1]
            if branch != BRANCH:
                self.violations.append('запись в ветку ' + branch)
            self.ref_writes += 1
            if self.before_ref:
                self.before_ref.pop(0)()
            if data['sha'] not in self.commits:
                return self.reply(422, {'message': 'Object does not exist'})
            if create and branch in self.refs:
                return self.reply(422, {'message': 'Reference already exists'})
            if not create and branch not in self.refs:
                return self.reply(422, {'message': 'Reference does not exist'})
            if not create and not self.descends(data['sha'], self.refs[branch]):
                return self.reply(422, {'message': 'Update is not a fast forward'})
            self.refs[branch] = data['sha']
            return self.reply(201 if create else 200, {'ref': 'refs/heads/' + branch, 'object': {'type': 'commit', 'sha': data['sha']}})
        self.violations.append('запись мимо Git Data API: %s %s' % (method, path))
        return nope

    def telegram(self, u, headers, body, url):
        if not u.path.startswith('/bot%s/' % BOT_TOKEN):
            self.violations.append('неверный адрес Telegram')
        if 'telegram' in self.down:
            raise OSError('нет связи с ' + url)
        what = u.path.rsplit('/', 1)[1].lower()
        ctype = headers.get('content-type', '')
        if what == 'senddocument':
            msg = BytesParser().parsebytes(b'Content-Type: ' + ctype.encode() + b'\r\n\r\n' + body)
            fields, doc = {}, None
            for part in msg.get_payload():
                name = part.get_param('name', header='content-disposition')
                raw = part.get_payload(decode=True)
                if name == 'document':
                    doc = (part.get_filename(), raw)
                else:
                    fields[name] = raw.decode()
            self.documents.append((str(fields.get('chat_id')), doc[0], doc[1].decode('utf-8'), fields.get('caption', '')))
        else:
            data = json.loads(body) if 'json' in ctype else {k: v[0] for k, v in parse_qs(body.decode() or u.query).items()}
            if what == 'sendmessage':
                if not 0 < len(data.get('text', '')) <= 4096:
                    self.violations.append('длина сообщения')
                if data.get('parse_mode'):
                    self.violations.append('parse_mode')
                self.messages.append((str(data['chat_id']), data['text']))
        return self.reply(200, {'ok': True, 'result': {'message_id': len(self.requests)}})

    # --- наблюдения ---
    def paths(self, host, since=0):
        return [unquote(urlsplit(x).path) for _, x in self.requests[since:] if urlsplit(x).hostname == host]

    def source_paths(self, since=0):
        """Запросы к источникам: без Telegram и без своего репозитория."""
        own = '/repos/' + PUB
        return [p for h in ('api.github.com', 'github.com', 'openrouter.ai') for p in self.paths(h, since) if not p.lower().startswith(own)]

    def texts(self):
        return [t for _, t in self.messages]


class Page(HTMLParser):
    """Видимый текст страницы по проектам и разделам: без script, style и элементов с hidden."""
    VOID = {'meta', 'link', 'br', 'hr', 'img', 'input', 'wbr', 'source', 'base', 'embed', 'area', 'col', 'track'}

    def __init__(self, html):
        super().__init__(convert_charrefs=True)
        self.html, self.stack, self.tags = html, [], []
        self.text, self.blocks, self.blocktags = '', {}, {}
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs, closed=False):
        a = dict(attrs)
        self.tags.append((tag, a))
        key = a.get('data-project') or (a.get('id') if tag == 'section' else None)
        if key:
            self.blocks.setdefault(key, '')
        for k in [s[1] for s in self.stack if s[1]]:
            self.blocktags.setdefault(k, []).append((tag, a))
        if tag not in self.VOID and not closed:
            self.stack.append((tag, key, tag in ('script', 'style', 'head', 'template', 'noscript') or 'hidden' in a))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs, closed=True)

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                break

    def handle_data(self, data):
        if any(s[2] for s in self.stack):
            return
        self.text += data + ' '
        for _, key, _ in self.stack:
            if key:
                self.blocks[key] += data + ' '

    def flat(self, key=None):
        """Текст без единого пробела: разряды и переносы не мешают сверке."""
        return re.sub(r'\s+', '', self.text if key is None else self.blocks[key])

    def has(self, key, tag):
        return any(t == tag for t, _ in self.blocktags.get(key, []))


class Case(unittest.TestCase):
    token = GH_TOKEN

    def setUp(self):
        env = {'BOT_TOKEN': BOT_TOKEN, 'OWNER_CHAT_ID': str(OWNER)}
        if self.token:
            env['GITHUB_TOKEN'] = self.token
        p = mock.patch.dict('os.environ', env)
        p.start()
        self.addCleanup(p.stop)
        if not self.token:
            import os
            os.environ.pop('GITHUB_TOKEN', None)
        self.w = World()
        self.slept = []
        self.uid = 0
        self.radar = self.start()

    def tearDown(self):
        self.assertEqual(self.w.violations, [])
        sent = ' '.join(self.w.texts()) + ' '.join(d[2] + d[3] for d in self.w.documents)
        public = b''.join(self.w.blobs.values()).decode('utf-8', 'replace') + repr(self.w.commits)
        for secret in (BOT_TOKEN, GH_TOKEN):
            self.assertNotIn(secret, sent + public, 'ключ попал наружу')

    def start(self):
        """Новый запуск программы: память пуста, мир прежний."""
        from bot import Radar
        return Radar(http=self.w.http, sleep=self.slept.append)

    def say(self, text, now=NOW, user=OWNER, chat=None, kind='private'):
        """Сообщение боту → тексты ответов на него."""
        self.uid += 1
        n = len(self.w.messages)
        self.radar.handle({'update_id': self.uid, 'message': {
            'message_id': self.uid, 'date': int(now.timestamp()), 'text': text,
            'from': {'id': user, 'is_bot': False, 'first_name': 'Т'},
            'chat': {'id': chat if chat is not None else user, 'type': kind}}}, now)
        return self.w.texts()[n:]

    def page(self):
        """Последняя страница: из ветки или из присланного файла."""
        return Page(self.w.files()['index.html'].decode('utf-8') if self.token else self.w.documents[-1][2])


def history(points=None, updated=None, **extra):
    """История в формате SPEC; points: {проект: [(время, звёзды), …]}."""
    h = {'version': 1, 'projects': {n: {'points': [[iso(t), s] for t, s in p]} for n, p in (points or {}).items()}}
    if updated:
        h['updated'] = iso(updated)
    h.update(extra)
    return h


clone = copy.deepcopy

"""Публикация в ветку gh-pages через Git Data API. GITHUB_TOKEN уходит только в репозиторий artemoffM8/ai-radar."""
import base64
import json

import model
from sources import UA

REPO = 'artemoffM8/ai-radar'
BRANCH = 'gh-pages'
API = 'https://api.github.com/repos/' + REPO + '/'
IDENTITY = {'name': 'ai-radar', 'email': 'ai-radar@example.invalid'}
TIMEOUT = 30


class PublishError(Exception):
    pass


class Publisher:
    def __init__(self, http, token):
        self.http, self.token = http, token

    def call(self, method, path, payload=None, ok=(200,), soft=()):
        """Возвращает (статус, json). Статусы из soft — не ошибка, остальные не из ok — PublishError."""
        headers = {'User-Agent': UA, 'Accept': 'application/vnd.github+json', 'X-GitHub-Api-Version': '2022-11-28',
                   'Authorization': 'Bearer ' + self.token}
        body = None
        if payload is not None:
            body = json.dumps(payload).encode('utf-8')
            headers['Content-Type'] = 'application/json'
        try:
            status, _, raw = self.http(method, API + path, headers=headers, body=body, timeout=TIMEOUT)
        except OSError:
            raise PublishError('GitHub недоступен (%s %s)' % (method, path.split('/')[0])) from None
        if status not in ok and status not in soft:
            raise PublishError('GitHub ответил %s (%s %s)' % (status, method, path.split('/')[0]))
        try:
            data = json.loads(raw.decode('utf-8')) if raw else None
        except ValueError:
            data = None
        return status, data

    def read(self):
        """(голова ветки, дерево, история) — ветки нет: (None, None, None). Не прочитали — PublishError."""
        status, ref = self.call('GET', 'git/ref/heads/' + BRANCH, soft=(404,))
        if status == 404:
            return None, None, None
        head = self.sha(ref.get('object') if isinstance(ref, dict) else None)
        _, commit = self.call('GET', 'git/commits/' + head)
        tree = self.sha(commit.get('tree') if isinstance(commit, dict) else None)
        _, listing = self.call('GET', 'git/trees/' + tree)
        entries = listing.get('tree') if isinstance(listing, dict) else None
        if not isinstance(entries, list) or listing.get('truncated'):
            raise PublishError('дерево ветки не прочитать')
        if not all(isinstance(e, dict) and isinstance(e.get('path'), str) for e in entries):
            raise PublishError('в дереве ветки записи неверного вида')
        found = [e for e in entries if e['path'] == 'history.json']
        if not found:
            return head, tree, None
        if len(found) > 1 or found[0].get('type') != 'blob':
            raise PublishError('history.json в дереве gh-pages неверного вида, ничего не записано')
        blob = self.sha(found[0])
        _, data = self.call('GET', 'git/blobs/' + blob)
        try:
            if not isinstance(data, dict) or data.get('encoding', 'base64') != 'base64' or not isinstance(data['content'], str):
                raise ValueError
            raw = base64.b64decode(data['content'])
            return head, tree, model.load_history(raw)
        except (KeyError, TypeError, ValueError):
            raise PublishError('history.json в gh-pages не разобрать, ничего не записано') from None
        except model.HistoryError as exc:
            raise PublishError('%s, ничего не записано' % exc) from None

    @staticmethod
    def sha(obj):
        value = obj.get('sha') if isinstance(obj, dict) else None
        if not isinstance(value, str) or not value:
            raise PublishError('неожиданный ответ GitHub')
        return value

    def push(self, head, tree, files, message):
        """Один коммит поверх головы. True — записано, False — конфликт (нужно перечитать ветку)."""
        entries = []
        for path, data in files.items():
            _, blob = self.call('POST', 'git/blobs', {'content': base64.b64encode(data).decode('ascii'), 'encoding': 'base64'}, ok=(200, 201))
            entries.append({'path': path, 'mode': '100644', 'type': 'blob', 'sha': self.sha(blob)})
        payload = {'tree': entries}
        if tree:
            payload['base_tree'] = tree
        _, new_tree = self.call('POST', 'git/trees', payload, ok=(200, 201))
        commit = {'message': message, 'tree': self.sha(new_tree), 'parents': [head] if head else [],
                  'author': dict(IDENTITY), 'committer': dict(IDENTITY)}
        _, made = self.call('POST', 'git/commits', commit, ok=(200, 201))
        sha = self.sha(made)
        if head:
            status, _ = self.call('PATCH', 'git/refs/heads/' + BRANCH, {'sha': sha, 'force': False}, soft=(409, 422))
        else:
            status, _ = self.call('POST', 'git/refs', {'ref': 'refs/heads/' + BRANCH, 'sha': sha}, ok=(200, 201), soft=(409, 422))
        return status not in (409, 422)

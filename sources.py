"""Источники: GitHub (звёзды, релизы) и OpenRouter (модели). Токены сюда не попадают."""
import hashlib
import json
import re
from datetime import timedelta

import model

UA = 'ai-radar/1.0 (+https://artemoffm8.github.io/ai-radar/)'
GITHUB_HEADERS = {'User-Agent': UA, 'Accept': 'application/vnd.github+json', 'X-GitHub-Api-Version': '2022-11-28'}
RECHECK = timedelta(hours=24)
TIMEOUT = 20
NAME = re.compile(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+')
FEED_FIELDS = re.compile(rb'<(?:id|updated)>([^<]*)</(?:id|updated)>')


class Obs:
    """Что удалось узнать за одно обновление."""

    def __init__(self):
        self.stars = {}           # проект → звёзды
        self.star_fail = []       # проекты без звёзд
        self.releases = {}        # проект → {'tag', 'date'} или None («стабильных релизов нет»)
        self.release_fail = []    # проекты, у которых релиз не проверился
        self.checks = {}          # проект → состояние проверки релиза, фиксируется после успешного применения
        self.models = None        # {id: описание} или None при сбое
        self.models_error = None

    @property
    def any(self):
        return bool(self.stars) or self.models is not None


class Collector:
    def __init__(self, http, projects, state, log):
        self.http, self.projects, self.state, self.log = http, projects, state, log
        self.exhausted = set()

    def collect(self, now):
        obs = Obs()
        self.models(obs)
        self.stars(obs)
        self.releases(obs, now)
        return obs

    # --- GitHub ---
    def api(self, url, resource):
        """GET к api.github.com без токена. None — нет ответа или исчерпан лимит."""
        if resource in self.exhausted:
            return None
        try:
            status, headers, body = self.http('GET', url, headers=dict(GITHUB_HEADERS), timeout=TIMEOUT)
        except OSError as exc:
            self.log('GitHub не ответил: %s' % exc)
            return None
        if status in (403, 429):
            remaining, secondary = headers.get('x-ratelimit-remaining'), 'retry-after' in headers
            if status == 429 or remaining == '0' or secondary:
                kind = headers.get('x-ratelimit-resource') or resource
                self.exhausted.update({'core', 'search'} if secondary and remaining != '0' else {'search' if kind == 'search' else 'core'})
                self.log('GitHub: лимит исчерпан (%s)' % kind)
                return None
        return status, headers, body

    @staticmethod
    def count(item):
        n = item.get('stargazers_count') if isinstance(item, dict) else None
        return n if isinstance(n, int) and not isinstance(n, bool) and n >= 0 else None

    def stars(self, obs):
        found = {}
        answer = self.api('https://api.github.com/search/repositories?q=%s&per_page=100'
                          % '+'.join('repo:' + n for n in self.projects), 'search')
        if answer and answer[0] == 200:
            try:
                for item in json.loads(answer[2].decode('utf-8')).get('items', []):
                    if isinstance(item.get('full_name'), str) and self.count(item) is not None:
                        found[item['full_name'].lower()] = self.count(item)
            except (ValueError, AttributeError, TypeError):
                found = {}
        for name in self.projects:
            if name.lower() in found:
                obs.stars[name] = found[name.lower()]
        for name in self.projects:
            if name in obs.stars:
                continue
            answer = self.api('https://api.github.com/repos/' + name, 'core')
            stars = None
            if answer and answer[0] == 200:
                try:
                    stars = self.count(json.loads(answer[2].decode('utf-8')))
                except ValueError:
                    pass
            if stars is None:
                obs.star_fail.append(name)
            else:
                obs.stars[name] = stars

    def feed(self, name):
        """Признак изменения ленты релизов; None, если лента не ответила."""
        try:
            status, _, body = self.http('GET', 'https://github.com/%s/releases.atom' % name,
                                        headers={'User-Agent': UA, 'Accept': 'application/atom+xml'}, timeout=TIMEOUT)
        except OSError as exc:
            self.log('лента релизов %s не ответила: %s' % (name, exc))
            return None
        fields = FEED_FIELDS.findall(body) if status == 200 else []
        return hashlib.sha256(b'\n'.join(fields)).hexdigest() if fields else None

    def releases(self, obs, now):
        for name in self.projects:
            sig, last = self.feed(name), self.state.get(name)
            fresh = last is not None and now - last['at'] <= RECHECK
            if sig is None and fresh:     # лента молчит, а прежняя проверка свежая: релиз прежний, отказ виден
                obs.release_fail.append(name)
                continue
            if fresh and sig == last['sig']:
                continue
            answer = self.api('https://api.github.com/repos/%s/releases/latest' % name, 'core')
            release = False
            if answer and answer[0] == 404:
                release = None
            elif answer and answer[0] == 200:
                try:
                    data = json.loads(answer[2].decode('utf-8'))
                    tag = data['tag_name']
                    if isinstance(tag, str) and tag:
                        when = model.parse_iso(data.get('published_at'))
                        if when:
                            release = {'tag': tag, 'date': model.iso(when)}
                except (ValueError, KeyError, TypeError):
                    pass
            if release is False:
                obs.release_fail.append(name)
                continue
            obs.releases[name] = release
            obs.checks[name] = {'sig': sig, 'at': now}

    # --- OpenRouter ---
    def models(self, obs):
        try:
            status, _, body = self.http('GET', 'https://openrouter.ai/api/v1/models',
                                        headers={'User-Agent': UA, 'Accept': 'application/json'}, timeout=30)
            if status != 200:
                raise ValueError('ответ %s' % status)
            obs.models = model.parse_models(body)
        except (OSError, ValueError) as exc:
            obs.models_error = str(exc)
            self.log('OpenRouter не ответил: %s' % exc)

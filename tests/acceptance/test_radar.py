"""Приёмка ai-radar по docs/SPEC.md. Без сети: записанные ответы, фиксированные часы, подменённая публикация."""
import contextlib
import io
import json
import re
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlsplit

from .world import BRANCH, LINK, NOW, OWNER, PROJECTS, Case, Page, at, clone, history, iso

ROOT = Path(__file__).resolve().parents[2]
UV, CODEX = 'astral-sh/uv', 'openai/codex'
AUTHOR = ('ai-radar', 'ai-radar@example.invalid')
H = timedelta(hours=1)
D = timedelta(days=1)
STALE = 'данныеустарели'
WAIT = 'накапливаем'


class Sandbox(Case):
    """Без GITHUB_TOKEN: страница приходит файлом, ничего не публикуется."""
    token = None

    def refresh(self, now=NOW):
        n = len(self.w.documents)
        self.say('/refresh', now)
        self.assertEqual(len(self.w.documents), n + 1, 'страница не пришла файлом')
        return self.page()

    def test_project_list_in_one_file(self):
        listed = [s.strip() for s in (ROOT / 'projects.txt').read_text(encoding='utf-8').splitlines() if s.strip() and not s.startswith('#')]
        self.assertEqual(sorted(listed), sorted(PROJECTS))
        for f in ROOT.rglob('*.py'):
            if 'tests' not in f.relative_to(ROOT).parts:
                self.assertNotIn('swift-composable-architecture', f.read_text(encoding='utf-8'), f.name)

    def test_refresh_sends_html_file_and_publishes_nothing(self):
        page = self.refresh()
        chat, name, html, _ = self.w.documents[0]
        self.assertEqual(chat, str(OWNER))
        self.assertTrue(name.endswith('.html'), name)
        self.assertTrue(html.lstrip().lower().startswith('<!doctype html'))
        self.assertEqual({m for m, u in self.w.requests if 'telegram' not in u}, {'GET'})
        self.assertIn('25.12.202621:00UTC', page.flat())
        self.assertNotIn(STALE, page.flat())

    def test_every_project_has_stars_and_honest_first_run(self):
        page = self.refresh()
        for name in PROJECTS:
            with self.subTest(name):
                self.assertIn(str(self.w.stars[name]), page.flat(name))
                self.assertIn(WAIT, page.flat(name))
                self.assertNotRegex(page.flat(name), r'\+\d', 'рост без истории')

    def test_latest_stable_release_not_alpha_or_build(self):
        page = self.refresh()
        want = {CODEX: ('rust-v0.180.0', '23.12.2026'), 'ggml-org/llama.cpp': ('v1.2.0', '16.12.2026'),
                'swiftlang/swift': ('swift-6.4.4-RELEASE', '16.12.2026'), 'NousResearch/hermes-agent': ('v1.1.1', '24.12.2026'),
                'ollama/ollama': ('v0.40.26', '24.12.2026'), UV: ('0.14.0', '17.12.2026')}
        for name, (tag, day) in want.items():
            with self.subTest(name):
                self.assertIn(tag, page.flat(name))
                self.assertIn(day, page.flat(name))
                self.assertNotRegex(page.flat(name), r'alpha|SNAPSHOT|canary|b137\d\d|-rc')

    def test_project_without_stable_release(self):
        self.w.latest[UV] = None
        self.assertIn('стабильныхрелизовнет', self.refresh().flat(UV).lower())

    def test_free_models(self):
        free = self.refresh().flat('models-free')
        for name in ('INTELLECT-4(free)', 'Flint1.1(free)', 'GLM5.3(free)', 'Gemma431B(free)', 'FreeModelsRouter'):
            self.assertIn(name, free)
        for name in ('Lyria', 'AutoRouter', 'FlintLatest', 'Astra'):
            self.assertNotIn(name, free, 'не бесплатная или псевдоним')

    def test_new_models_only_last_7_days(self):
        new = self.refresh().flat('models-new')
        for name in ('KimiK3.2Flash', 'Hy4.1flash', 'INTELLECT-4'):
            self.assertIn(name, new)
        for name in ('Astra', 'Lyria4', 'Flint'):
            self.assertNotIn(name, new)

    def test_price_changes(self):
        self.assertIn(WAIT, self.refresh().flat('models-prices'))
        self.w.models = clone(self.w.models)
        by = {m['id']: m for m in self.w.models}
        by['moonshotai/kimi-k3.2-flash']['pricing']['prompt'] = '0.0000005'
        by['openrouter/auto']['pricing']['prompt'] = '0.000001'
        by['~recursive/flint-latest:free']['pricing']['prompt'] = '0.000001'
        page = self.refresh(NOW + 6 * H)
        prices = page.flat('models-prices')
        self.assertIn('KimiK3.2Flash', prices)
        self.assertRegex(page.blocks['models-prices'], r'(?s)0\.30?(?!\d).*0\.50?(?!\d)')
        self.assertNotRegex(prices, r'AutoRouter|FlintLatest|Hy4|-1')
        self.assertIn('KimiK3.2Flash', self.refresh(NOW + 12 * H).flat('models-prices'), 'изменение видно всю неделю')
        self.assertNotIn('KimiK3.2Flash', self.refresh(NOW + 8 * D).flat('models-prices'))

    def test_page_is_self_contained_and_safe(self):
        self.w.models = clone(self.w.models)
        evil = '"><script>alert(1)</script><img src=x onerror=alert(2)>'
        self.w.models[0].update(name=evil)
        self.w.models[1].update(id='javascript:alert(3)//"onclick="x', name='</section></article>' + evil)
        self.w.latest[UV]['tag_name'] = "v1'\"><svg onload=alert(4)>"
        self.w.latest[UV]['html_url'] = 'javascript:alert(5)'
        self.w.latest[CODEX]['html_url'] = 'https://evil.example/x'
        self.refresh()
        page = self.refresh(NOW + 6 * H)
        self.assertIn('alert(1)', page.flat('models-new'), 'чужое имя показано текстом')
        self.assertIn('alert(4)', page.flat(UV))
        for tag, a in page.tags:
            self.assertNotIn(tag, ('img', 'iframe', 'link', 'object', 'embed', 'base', 'form', 'video', 'audio', 'image'))
            self.assertFalse([k for k in a if k.startswith('on')], (tag, a))
            self.assertFalse({'src', 'srcset', 'poster', 'data', 'action', 'background'} & set(a), (tag, a))
            for k in ('href', 'xlink:href'):
                if a.get(k) and not a[k].startswith('#'):
                    u = urlsplit(a[k])
                    self.assertEqual(u.scheme, 'https', a[k])
                    self.assertIn(u.netloc, ('github.com', 'openrouter.ai'))
        self.assertNotRegex(page.html, r'(?i)@import|url\(\s*[\'"]?(?!#)[^)\s]')
        self.assertLessEqual(sum(t == 'script' for t, _ in page.tags), 1)
        for name in PROJECTS:
            self.assertIn(name, page.blocks)
            self.assertIn(('a', 'https://github.com/' + name), [(t, a.get('href')) for t, a in page.tags])

    def test_phone_theme_and_language(self):
        page = self.refresh()
        self.assertIn('ru', [a.get('lang') for t, a in page.tags if t == 'html'])
        self.assertTrue([a for t, a in page.tags if t == 'meta' and a.get('name') == 'viewport' and 'width=device-width' in a.get('content', '')])
        self.assertIn('prefers-color-scheme', page.html)
        live = [a for _, a in page.tags if a.get('id') == 'stale-live']
        self.assertEqual(len(live), 1)
        self.assertIn('hidden', live[0])

    def test_failed_sources_keep_previous_data_with_date(self):
        first = self.refresh()
        self.w.down = {'search', 'repos', 'latest', 'atom', 'models'}
        for i, net in enumerate((False, True)):
            self.w.net_error = net
            page = self.refresh(NOW + (i + 1) * 6 * H)
            for name in PROJECTS:
                self.assertIn(str(self.w.stars[name]), page.flat(name))
                self.assertIn('25.12.202621:00UTC', page.flat(name))
            self.assertIn('0.14.0', page.flat(UV))
            self.assertIn('GLM5.3(free)', page.flat('models-free'))
            self.assertIn('25.12.202621:00UTC', page.flat('models-free') + page.flat('models-new') + page.flat())
            self.assertNotIn(STALE, page.flat(), 'ещё не 13 часов')
        self.assertNotIn(STALE, first.flat())
        page = self.refresh(NOW + 13 * H + timedelta(minutes=1))
        self.assertIn(STALE, page.flat(UV))
        self.assertIn(STALE, page.flat())

    def test_bad_models_answer_is_failure_not_empty_list(self):
        self.refresh()
        for i, raw in enumerate((b'{"data": []}', b'<html>oops', b'{"error": 1}', b'null')):
            with self.subTest(raw):
                self.w.models_raw = raw
                self.assertIn('GLM5.3(free)', self.refresh(NOW + (i + 1) * H).flat('models-free'))
        self.w.models_raw = None
        self.assertNotIn('Kimi', self.refresh(NOW + 5 * H).flat('models-prices'), 'сбой не создаёт изменений цен')

    def test_first_run_with_dead_source_shows_no_zero(self):
        self.w.down = {UV, 'models'}
        self.w.hidden_from_search = {UV}
        page = self.refresh()
        self.assertIn(str(self.w.stars[CODEX]), page.flat(CODEX))
        self.assertIn('нетданных', page.flat(UV).lower())
        self.assertNotRegex(page.flat(UV), r'(?<![\d.:])0(?![\d.:])')
        self.assertIn('нетданных', page.flat('models-free').lower())

    def test_missing_in_search_is_asked_directly(self):
        self.w.hidden_from_search = {UV}
        self.assertIn(str(self.w.stars[UV]), self.refresh().flat(UV))
        self.assertIn('/repos/' + UV, self.w.paths('api.github.com'))
        self.assertNotIn('/repos/' + CODEX, self.w.paths('api.github.com'))

    def test_request_budget(self):
        self.refresh()
        api = self.w.paths('api.github.com')
        self.assertLessEqual(len(api), 13, 'поиск и 12 релизов')
        n = len(self.w.requests)
        self.refresh(NOW + H)
        self.assertEqual(self.w.paths('api.github.com', n), ['/search/repositories'], 'ленты не менялись')
        self.w.atom[UV] = self.w.atom[UV].replace('0.14.0', '0.14.1')
        self.w.latest[UV].update(tag_name='0.14.1', published_at='2026-12-25T22:30:00Z')
        self.w.down = {'latest'}
        self.assertIn('0.14.0', self.refresh(NOW + 2 * H).flat(UV))
        self.w.down = set()
        n = len(self.w.requests)
        page = self.refresh(NOW + 3 * H)
        self.assertIn('0.14.1', page.flat(UV), 'неудачная проверка релиза повторяется')
        self.assertIn('25.12.2026', page.flat(UV))
        self.assertEqual(self.w.paths('api.github.com', n).count('/repos/%s/releases/latest' % UV), 1)
        self.assertEqual(len(self.w.paths('api.github.com', n)), 2)
        n = len(self.w.requests)
        self.refresh(NOW + 30 * H)
        self.assertEqual(len(self.w.paths('api.github.com', n)), 13, 'раз в сутки проверка без изменений ленты')

    def test_exhausted_limit_stops_api_but_not_the_rest(self):
        self.w.limited = {'core', 'search'}
        page = self.refresh()
        api = self.w.paths('api.github.com')
        self.assertLessEqual(len(api), 2, 'после отказа по лимиту больше не спрашивать')
        self.assertIn('GLM5.3(free)', page.flat('models-free'))
        self.w.limited = {'core'}
        self.assertIn(str(self.w.stars[UV]), self.refresh(NOW + H).flat(UV), 'лимит поиска отдельный')

    def test_refresh_limit(self):
        self.refresh()
        n = len(self.w.requests)
        for sec in (1, 60, 299):
            answer = self.say('/refresh', NOW + timedelta(seconds=sec))
            self.assertEqual(len(answer), 1)
            self.assertRegex(answer[0], r'\d')
        self.assertEqual(self.w.source_paths(n), [])
        self.assertEqual(len(self.w.documents), 1)
        self.refresh(NOW + timedelta(seconds=300))

    def test_status_and_help(self):
        self.assertIn(LINK, self.say('/status')[0])
        self.refresh()
        answer = self.say('/status', NOW + H)
        self.assertEqual(len(answer), 1)
        self.assertIn('25.12.202621:00UTC', re.sub(r'\s', '', answer[0]))
        self.assertIn(LINK, answer[0])
        self.w.down = {'models'}
        self.refresh(NOW + 2 * H)
        self.assertIn('openrouter', self.say('/status', NOW + 2 * H)[0].lower())
        n = len(self.w.requests)
        for text in ('/help', '/start', 'привет'):
            answer = self.say(text)
            self.assertEqual(len(answer), 1)
            for command in ('/status', '/refresh', '/help'):
                self.assertIn(command, answer[0])
        self.assertEqual(self.w.source_paths(n), [])

    def test_strangers_get_silence(self):
        for text in ('/refresh', '/status', '/help', 'привет'):
            self.say(text, user=555)
            self.say(text, user=555, chat=OWNER)
            self.say(text, user=OWNER, chat=-100123, kind='group')
        for update in ({'update_id': 90}, {'update_id': 91, 'message': {'message_id': 1, 'date': 0, 'chat': {'id': OWNER, 'type': 'private'}}},
                       {'update_id': 92, 'callback_query': {'id': '1', 'from': {'id': 555}, 'data': '/refresh'}}):
            self.radar.handle(update, NOW)
        self.assertEqual(self.w.requests, [])
        self.refresh()

    def test_secrets_never_printed(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out), self.capture_logs(out):
            self.w.down = {'telegram', 'models', 'search', 'repos'}
            self.w.net_error = True
            for i, text in enumerate(('/refresh', '/status', '/help')):
                with contextlib.suppress(OSError):
                    self.say(text, NOW + i * H)
                with contextlib.suppress(OSError):
                    self.radar.tick(NOW + i * 6 * H)
        self.assertNotIn('TEST-bot-token', out.getvalue())

    @contextlib.contextmanager
    def capture_logs(self, out):
        import logging
        handler = logging.StreamHandler(out)
        logging.getLogger().addHandler(handler)
        try:
            yield
        finally:
            logging.getLogger().removeHandler(handler)


class Growth(Case):
    """Рост, график и прореживание по истории из ветки gh-pages."""

    def published(self, points, now=NOW, **extra):
        self.w.seed(history({UV: points}, updated=points[-1][0], **extra))
        self.radar.tick(now)
        return self.page()

    def test_growth_for_7_days_and_chart(self):
        s = self.w.stars[UV]
        page = self.published([(NOW - 10 * D, s - 5000), (NOW - 7 * D - 3 * H, s - 1234), (NOW - 3 * D, s - 400), (NOW - 6 * H, s - 9)])
        self.assertIn('+1234', page.flat(UV))
        self.assertNotIn(WAIT, page.flat(UV))
        self.assertTrue(page.has(UV, 'svg'))
        self.assertTrue(page.has(UV, 'polyline') or page.has(UV, 'path'))
        self.assertIn(WAIT, page.flat(CODEX))

    def test_no_growth_without_week_old_point(self):
        s = self.w.stars[UV]
        page = self.published([(NOW - 12 * D, s - 7777), (NOW - 5 * D, s - 333), (NOW - 6 * H, s - 9)])
        self.assertIn(WAIT, page.flat(UV))
        self.assertNotRegex(page.flat(UV), r'\+\d|7777|333')
        self.assertTrue(page.has(UV, 'svg'), 'график уже есть')

    def test_thinning_after_30_days(self):
        old = NOW - 40 * D
        day = old.replace(hour=0)
        points = [(day + h * H, 100 + h) for h in (0, 6, 12, 18)] + [(NOW - 20 * D + h * H, 200 + h) for h in (-12, -6, 0)]
        self.published(points)
        got = self.w.history()['projects'][UV]['points']
        self.assertEqual(got[0], [iso(day + 18 * H), 118])
        self.assertEqual([p[1] for p in got[1:4]], [188, 194, 200])
        self.assertEqual(got[4], [iso(NOW), self.w.stars[UV]])
        self.assertEqual(len(got), 5)

    def test_failed_project_adds_no_point(self):
        self.w.hidden_from_search = {UV}
        self.w.down = {UV}
        page = self.published([(NOW - 20 * H, 93000)])
        self.assertEqual(self.w.history()['projects'][UV]['points'], [[iso(NOW - 20 * H), 93000]])
        self.assertIn('93000', page.flat(UV))
        self.assertIn('25.12.202601:00UTC', page.flat(UV))
        self.assertIn(STALE, page.flat(UV))
        self.assertNotIn(STALE, page.flat(CODEX))


class Publish(Case):
    """Публикация в подменённый репозиторий."""

    def check_commit(self, parents):
        head = self.w.commits[self.w.refs[BRANCH]]
        self.assertEqual(head['parents'], parents)
        for who in ('author', 'committer'):
            self.assertEqual((head[who]['name'], head[who]['email']), AUTHOR)
        self.assertLessEqual({'index.html', 'history.json', '.nojekyll'}, set(self.w.files()))
        self.assertEqual(self.w.refs['main'], self.w.main)

    def uv(self):
        return self.w.history()['projects'][UV]['points']

    def test_first_run_creates_branch(self):
        self.radar.tick(NOW)
        self.check_commit([])
        h = self.w.history()
        self.assertEqual((h['version'], h['updated']), (1, iso(NOW)))
        self.assertEqual({n: p['points'] for n, p in h['projects'].items()}, {n: [[iso(NOW), self.w.stars[n]]] for n in PROJECTS})
        self.assertEqual(h['projects'][CODEX]['release']['tag'], 'rust-v0.180.0')
        self.assertEqual(h['models']['items']['moonshotai/kimi-k3.2-flash']['prompt'], '0.0000003')
        self.assertIn(WAIT, self.page().flat(UV))
        self.assertEqual(self.w.messages, [], 'плановый успех — без сообщений')

    def test_next_run_is_one_commit_on_top(self):
        self.radar.tick(NOW)
        old = self.w.seed(self.w.files()['history.json'], files={'CNAME': b'keep me'})
        n = len(self.w.commits)
        self.radar.tick(at(26, 0))
        self.check_commit([old])
        self.assertEqual(len(self.w.commits), n + 1)
        self.assertEqual(self.w.files()['CNAME'], b'keep me')
        self.assertEqual([p[0] for p in self.uv()], [iso(NOW), iso(at(26, 0))])

    def foreign(self, stars):
        """Чужой коммит успел раньше: в истории новая точка."""
        def push():
            h = self.w.history() if BRANCH in self.w.refs else history({UV: []}, updated=NOW)
            h['projects'][UV]['points'].append([iso(NOW - timedelta(minutes=stars)), stars])
            self.w.seed(h)
        return push

    def test_conflict_rereads_and_keeps_both(self):
        self.w.seed(history({UV: [(NOW - D, 93000)]}, updated=NOW - D))
        self.w.before_ref = [self.foreign(7), self.foreign(5)]
        self.radar.tick(NOW)
        self.assertEqual(self.uv(), [[iso(NOW - D), 93000], [iso(NOW - timedelta(minutes=7)), 7], [iso(NOW - timedelta(minutes=5)), 5],
                                     [iso(NOW), self.w.stars[UV]]])
        self.assertEqual(self.w.ref_writes, 3)
        self.assertEqual(self.w.source_paths().count('/search/repositories'), 1, 'источники повторно не спрашиваются')
        self.assertEqual(self.w.messages, [])

    def test_conflict_on_first_run(self):
        self.w.before_ref = [self.foreign(7)]
        self.radar.tick(NOW)
        self.assertEqual(self.uv(), [[iso(NOW - timedelta(minutes=7)), 7], [iso(NOW), self.w.stars[UV]]])

    def test_endless_conflict_gives_up(self):
        self.w.seed(history({UV: [(NOW - D, 93000)]}, updated=NOW - D))
        self.w.before_ref = [self.foreign(i) for i in range(30, 0, -1)]
        self.say('/refresh')
        self.assertLessEqual(self.w.ref_writes, 5)
        self.assertNotIn(self.w.stars[UV], [p[1] for p in self.uv()])
        self.assertRegex(self.say('/status')[0].lower(), 'сбой|ошибк|не удал')

    def test_unreadable_history_is_never_overwritten(self):
        for raw, down in ((history({UV: [(NOW - D, 93000)]}), {'pub-read'}), (b'{"version": 1, "proj', set()), (b'[]', set())):
            with self.subTest(raw=str(raw)[:20]):
                self.w.down = set()
                head = self.w.seed(raw)
                self.w.down = down
                self.radar = self.start()
                self.say('/refresh')
                self.assertEqual(self.w.refs[BRANCH], head)
                self.assertEqual(self.w.ref_writes, 0)

    def test_refresh_publishes_and_answers_with_link(self):
        answers = self.say('/refresh')
        self.assertIn(LINK, answers[-1])
        self.assertEqual(self.w.documents, [])
        self.check_commit([])

    def test_restart_reads_history_and_keeps_schedule(self):
        self.radar.tick(NOW)
        head = self.w.refs[BRANCH]
        self.radar = self.start()
        self.radar.tick(NOW + H)
        self.assertEqual(self.w.refs[BRANCH], head, 'плановый час уже отработан')
        self.assertIn('25.12.202621:00UTC', re.sub(r'\s', '', self.say('/status', NOW + H)[0]))
        self.radar = self.start()
        self.radar.tick(at(26, 1))
        self.assertEqual(len(self.uv()), 2, 'пропущенный час догоняется при старте')


class Schedule(Case):
    def runs(self):
        return self.w.source_paths().count('/search/repositories')

    def test_every_6_hours_utc_once(self):
        self.radar.tick(NOW)
        self.assertEqual(self.runs(), 1)
        t = NOW
        while t < at(27, 0):
            t += timedelta(minutes=10)
            self.radar.tick(t)
        self.assertEqual([p[0] for p in self.w.history()['projects'][UV]['points']],
                         [iso(NOW)] + [iso(at(26, h)) for h in (0, 6, 12, 18)] + [iso(at(27, 0))])
        self.assertEqual(self.w.messages, [])

    def slots(self, *states):
        """Плановые часы подряд: множество отказов на каждый → сообщения владельцу по часам."""
        got = []
        for down in states:
            n = len(self.w.messages)
            self.w.down = down
            for minute in (0, 1, 30):
                self.radar.tick(self.t + timedelta(minutes=minute))
            self.t += 6 * H
            self.assertTrue(all(c == str(OWNER) for c, _ in self.w.messages))
            got.append(len(self.w.messages) - n)
        return got

    def test_alert_after_two_failures_and_recovery(self):
        self.t = at(26, 0)
        ok = set()
        self.assertEqual(self.slots(ok, {'models'}, ok, {'models'}, {'pub'}, {'models'}, {'search', 'repos'}, ok, ok), [0, 0, 0, 0, 1, 0, 0, 1, 0])
        self.assertEqual(self.slots({'pub-write'}, {'pub-write'}, ok), [0, 1, 1], 'новая авария — новое сообщение')

    def test_partial_failure_is_not_alarm(self):
        self.t = at(26, 0)
        self.w.hidden_from_search = {UV}
        self.assertEqual(self.slots({UV}, {UV}, {UV}), [0, 0, 0])
        self.assertIn(UV, self.say('/status', self.t)[0])

    def test_manual_refresh_does_not_touch_counter(self):
        self.t = at(26, 0)
        self.assertEqual(self.slots({'models'}), [0])
        self.say('/refresh', self.t - 3 * H)
        self.say('/refresh', self.t - 2 * H)
        self.assertEqual(self.slots({'models'}), [1])

    def test_alert_is_repeated_until_delivered(self):
        self.t = at(26, 0)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.slots({'models'}, {'models', 'telegram'}), [0, 0])
        self.w.down = {'models'}
        self.radar.tick(self.t - 4 * H)
        self.radar.tick(self.t - 3 * H)
        self.assertEqual(len(self.w.messages), 1)


class Fake(Case):
    """Самопроверка подставного мира: он ловит запрещённое. Реализация здесь не участвует."""

    def start(self):
        return None

    def test_fake_rejects_non_fast_forward_and_flags_leaks(self):
        self.w.seed(history({}))
        lone = self.w.commit({'x': b'1'}, [])
        auth = {'Authorization': 'Bearer ghtest_not_a_real_token', 'User-Agent': 'x'}
        base = 'https://api.github.com/repos/artemoffM8/ai-radar/git/refs/heads/gh-pages'
        self.assertEqual(self.w.http('PATCH', base, auth, json.dumps({'sha': lone}).encode())[0], 422)
        self.assertEqual(self.w.violations, [])
        self.w.http('PATCH', base, auth, json.dumps({'sha': lone, 'force': True}).encode())
        self.w.http('GET', 'https://api.github.com/repos/astral-sh/uv', auth)
        self.assertEqual(len(self.w.violations), 2)
        self.w.violations.clear()

    def test_page_parser(self):
        p = Page('<head><title>t</title></head><b hidden id="stale-live">данные устарели</b><article data-project="a/b"><p>1\u00a0234<svg><path d=""/></svg></article>'
                 '<section id="models-new">x &lt;b&gt;</section><script>no</script>')
        self.assertEqual((p.flat('a/b'), p.flat('models-new'), p.flat()), ('1234', 'x<b>', '1234x<b>'))
        self.assertTrue(p.has('a/b', 'path'))

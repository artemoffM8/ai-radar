"""Восстановление: строгое чтение gh-pages, повтор загрузки истории, лента релизов, плановый час и ручной /refresh.
Каждый случай — с соседним корректным."""
import base64
import json
import unittest
from datetime import timedelta

import publish
from tests.acceptance.world import NOW, Case, at, iso
from tests.test_history import UV, base

GOOD = {'object': {'sha': 'h1'}}


def fake(tree, blob=None, ref=GOOD, commit=None):
    """http для Publisher: ответы записаны, методы запросов фиксируются."""
    calls = []

    def http(method, url, headers=None, body=None, timeout=30):
        calls.append(method)
        path = url.split('/repos/' + publish.REPO + '/')[1]
        data = {'git/ref/heads/gh-pages': ref, 'git/commits/h1': {'tree': {'sha': 't1'}} if commit is None else commit,
                'git/trees/t1': tree, 'git/blobs/b1': blob}[path]
        return 200, {}, json.dumps(data).encode()
    http.calls = calls
    return http


def entry(**kw):
    return dict({'path': 'history.json', 'type': 'blob', 'sha': 'b1'}, **kw)


class StrictRead(unittest.TestCase):
    def read(self, **kw):
        http = fake(**kw)
        try:
            return publish.Publisher(http, 'tok').read()
        finally:
            self.assertEqual(set(http.calls) - {'GET'}, set(), 'ничего не пишем')

    def test_unusable_history_entry_or_answer_is_an_error(self):
        content = {'encoding': 'base64', 'content': 'e30='}
        cases = {
            'не blob': dict(tree={'tree': [entry(type='tree')]}),
            'нет sha': dict(tree={'tree': [{'path': 'history.json', 'type': 'blob'}]}),
            'sha не строка': dict(tree={'tree': [entry(sha=5)]}),
            'пустой sha': dict(tree={'tree': [entry(sha='')]}),
            'дубль': dict(tree={'tree': [entry(), entry()]}),
            'элемент не объект': dict(tree={'tree': ['x', entry()]}),
            'элемент без path': dict(tree={'tree': [{'type': 'blob'}]}),
            'дерево не список': dict(tree={'tree': {}}),
            'дерево — список': dict(tree=[]),
            'ref списком': dict(tree={'tree': []}, ref=[]),
            'ref без sha': dict(tree={'tree': []}, ref={'object': {}}),
            'commit списком': dict(tree={'tree': []}, commit=[]),
            'blob списком': dict(tree={'tree': [entry()]}, blob=[]),
            'blob без content': dict(tree={'tree': [entry()]}, blob={'encoding': 'base64'}),
            'content не строка': dict(tree={'tree': [entry()]}, blob={'content': 5}),
            'blob не base64': dict(tree={'tree': [entry()]}, blob={'encoding': 'utf-8', 'content': 'e30='}),
            'blob не история': dict(tree={'tree': [entry()]}, blob=content),
        }
        for what, kw in cases.items():
            with self.subTest(what), self.assertRaises(publish.PublishError):
                self.read(**kw)

    def test_no_entry_means_no_history_and_good_entry_is_read(self):
        self.assertEqual(self.read(tree={'tree': [{'path': 'index.html', 'type': 'blob', 'sha': 'x'}]}), ('h1', 't1', None))
        raw = base64.b64encode(json.dumps(base()).encode()).decode()
        head, tree, hist = self.read(tree={'tree': [entry()]}, blob={'encoding': 'base64', 'content': raw})
        self.assertEqual((head, tree, hist['version']), ('h1', 't1', 1))


class RetryLoading(Case):
    last = {'time': iso(NOW), 'verdict': 'частично', 'problems': ['x'], 'star_fail': [], 'release_fail': [], 'models_failed': False}

    def test_failed_read_is_not_a_load_and_status_recovers(self):
        self.w.seed(base(updated=iso(NOW), last_run=self.last))
        self.w.down = {'pub-read'}
        self.assertIn('ещё не было', self.say('/status')[0])
        self.w.down = set()
        text = self.say('/status')[0]
        self.assertIn('25.12.2026 21:00', text)
        self.assertIn('частично', text)
        n = len(self.w.paths('api.github.com'))
        self.say('/status')
        self.assertEqual(len(self.w.paths('api.github.com')), n, 'загружено — читать снова не нужно')

    def test_scheduled_run_with_unreadable_history_is_one_failure_without_rereads(self):
        self.w.down = {'pub-read'}
        self.radar.tick(NOW)
        self.assertEqual(self.radar.streak, 1)
        n = len(self.w.requests)
        for minute in (1, 2, 30):
            self.radar.tick(NOW + timedelta(minutes=minute))
        self.assertEqual((len(self.w.requests), self.radar.streak), (n, 1))
        self.radar.tick(NOW + timedelta(hours=3))
        self.assertEqual(self.radar.streak, 2)
        self.assertEqual(len(self.w.texts()), 1)

    def test_own_update_is_shown_by_status(self):
        old = iso(NOW - timedelta(hours=9))
        self.w.seed(base(updated=old, last_run=dict(self.last, time=old, verdict='сбой')))
        self.w.down = {'pub-read'}
        self.say('/refresh')
        self.w.down = set()
        self.say('/refresh', now=NOW + timedelta(minutes=10))
        text = self.say('/status', now=NOW + timedelta(minutes=11))[0]
        self.assertIn('25.12.2026 21:10', text)
        self.assertNotIn('сбой', text.split('\n')[0])


class ReleaseFeedDown(Case):
    def seeded(self, checked):
        h = base(updated=iso(NOW - timedelta(hours=6)))
        h['projects'][UV].update(release={'tag': 'old', 'date': iso(NOW - timedelta(days=9))},
                                 release_checked=iso(checked), release_sig='s')
        self.w.seed(h)
        self.w.down = {'atom'}

    def asked(self):
        return '/repos/%s/releases/latest' % UV in [p.lower() for p in self.w.source_paths()]

    def test_fresh_check_keeps_release_and_reports_partial(self):
        self.seeded(NOW - timedelta(hours=2))
        self.say('/refresh')
        self.assertFalse(self.asked())
        self.assertEqual(self.w.history()['projects'][UV]['release']['tag'], 'old')
        self.assertIn(UV, self.w.history()['last_run']['release_fail'])
        self.assertIn('релиз сейчас не проверен', self.w.files()['index.html'].decode())
        self.assertIn('частично', self.say('/status')[0])

    def test_old_check_asks_latest_and_success_counts(self):
        self.seeded(NOW - timedelta(hours=25))
        self.say('/refresh')
        self.assertTrue(self.asked())
        self.assertNotIn(UV, self.w.history()['last_run']['release_fail'])
        self.assertNotEqual(self.w.history()['projects'][UV]['release']['tag'], 'old')


class ManualRefreshKeepsSchedule(Case):
    def test_refresh_after_slot_start_does_not_cancel_scheduled_run(self):
        self.radar.tick(at(25, 5, 59))
        self.say('/refresh', now=at(25, 6, 0, 10))
        self.w.down = {'pub'}
        self.radar.tick(at(25, 6, 0, 40))
        self.assertEqual(self.radar.streak, 1)
        self.radar.tick(at(25, 12, 0, 5))
        self.assertEqual(self.radar.streak, 2)
        alerts = [t for t in self.w.texts() if 'два плановых' in t]
        self.assertEqual(len(alerts), 1)

    def test_refresh_before_first_tick_is_not_a_reconciliation_basis(self):
        self.say('/refresh', now=at(25, 6, 0, 10))
        self.radar.tick(at(25, 6, 0, 40))
        self.assertEqual(self.w.history()['last_run']['time'], iso(at(25, 6, 0, 40)))

    def test_history_read_at_start_still_skips_a_done_slot(self):
        self.w.seed(base(updated=iso(at(25, 6, 0, 10))))
        self.radar = self.start()
        self.radar.tick(at(25, 6, 0, 40))
        self.assertEqual(self.w.source_paths(), [])
        self.radar.tick(at(25, 12, 0, 40))
        self.assertTrue(self.w.source_paths())

"""Строгая история, годные записи OpenRouter, слияние при конфликте, лимиты GitHub,
состояние проверок релизов, чистка старых цен. Каждый случай — с соседним корректным."""
import copy
import json
import unittest
from datetime import timedelta

import model
import sources
from tests.acceptance.world import BRANCH, NOW, PROJECTS, Case, iso

UV = 'astral-sh/uv'
ITEM = {'name': 'M', 'created': 1, 'prompt': '0.1', 'completion': '0.2', 'free': False}


def load(data):
    return model.load_history(json.dumps(data).encode())


def base(**extra):
    h = {'version': 1, 'updated': iso(NOW), 'projects': {UV: {'points': [[iso(NOW), 5]], 'release': None}}}
    h.update(extra)
    return h


def models_block(**extra):
    m = {'since': iso(NOW), 'checked': iso(NOW), 'items': {'a/b': dict(ITEM)}, 'changes': []}
    m.update(extra)
    return m


class StrictHistory(unittest.TestCase):
    def test_present_field_of_wrong_type_is_an_error(self):
        def with_project(**rec):
            return base(projects={UV: dict({'points': [], 'release': None}, **rec)})

        bad = {
            'projects список': base(projects=[]),
            'проект не объект': base(projects={UV: []}),
            'points не список': with_project(points='x'),
            'точка не список': with_project(points=['x']),
            'время точки': with_project(points=[['не время', 1]]),
            'звёзды точки': with_project(points=[[iso(NOW), 'много']]),
            'отрицательные звёзды': with_project(points=[[iso(NOW), -1]]),
            'release строка': with_project(release='0.1'),
            'release список': with_project(release=[]),
            'release без тега': with_project(release={'date': iso(NOW)}),
            'models список': base(models=[]),
            'models null': base(models=None),
            'items список': base(models=models_block(items=[])),
            'запись модели': base(models=models_block(items={'a/b': 5})),
            'created строкой': base(models=models_block(items={'a/b': dict(ITEM, created='1')})),
            'changes словарь': base(models=models_block(changes={})),
            'изменение не объект': base(models=models_block(changes=['x'])),
            'old не пара': base(models=models_block(changes=[{'time': iso(NOW), 'id': 'a/b', 'old': ['1'], 'new': ['1', '2']}])),
            'checked не время': base(models=models_block(checked=5)),
            'updated не время': base(updated=5),
        }
        for what, data in bad.items():
            with self.subTest(what):
                with self.assertRaises(model.HistoryError):
                    load(data)

    def test_missing_fields_are_fine_and_extras_survive(self):
        self.assertEqual(load({'version': 1})['projects'], {})
        got = load({'version': 1, 'projects': {UV: {}}})['projects'][UV]
        self.assertEqual((got['points'], got['release']), ([], None))
        change = {'time': iso(NOW), 'id': 'a/b', 'name': 'M', 'old': ['1', '2'], 'new': ['2', '2'], 'why': 'x'}
        data = base(extra_top=1, models=models_block(extra_m=2, items={'a/b': dict(ITEM, extra_i=3)}, changes=[change]))
        data['projects'][UV].update(extra_p=4, release={'tag': 'v1', 'date': iso(NOW), 'extra_r': 5})
        got = load(data)
        self.assertEqual((got['extra_top'], got['models']['extra_m'], got['models']['items']['a/b']['extra_i']), (1, 2, 3))
        self.assertEqual((got['projects'][UV]['extra_p'], got['projects'][UV]['release']['extra_r']), (4, 5))
        self.assertEqual(got['models']['changes'][0]['why'], 'x')

    def test_version_is_still_required(self):
        with self.assertRaises(model.HistoryError):
            load({'projects': {}})


class StrictHistoryPublication(Case):
    def test_broken_history_is_not_overwritten(self):
        self.w.seed(base(projects={UV: {'points': 'oops', 'release': None}}))
        head = self.w.refs[BRANCH]
        self.say('/refresh')
        self.assertEqual((self.w.refs[BRANCH], self.w.ref_writes), (head, 0))

    def test_good_history_is_extended(self):
        old = base(updated=iso(NOW - timedelta(hours=6)))
        old['projects'][UV]['points'] = [[iso(NOW - timedelta(hours=6)), 5]]
        self.w.seed(old)
        head = self.w.refs[BRANCH]
        self.say('/refresh')
        self.assertNotEqual(self.w.refs[BRANCH], head)
        self.assertEqual(len(self.w.history()['projects'][UV]['points']), 2)


def entry(i, **kw):
    e = {'id': 'm/%d' % i, 'name': 'M%d' % i, 'created': 1700000000 + i, 'pricing': {'prompt': '0.000001', 'completion': '0.000002'}}
    e.update(kw)
    return e


def parse(entries):
    return model.parse_models(json.dumps({'data': entries}).encode())


class ParseModels(unittest.TestCase):
    def test_bad_entries_are_skipped(self):
        bad = [entry(1, created=None), entry(2, created='1700000000'), entry(3, pricing={'prompt': '1'}),
               entry(4, pricing={'prompt': 1, 'completion': '2'}), entry(5, pricing={'prompt': 'много', 'completion': '2'}),
               entry(6, pricing=None), 'мусор', {'name': 'без id'}]
        good = [entry(i) for i in range(10, 10 + len(bad) + 1)]
        items = parse(bad + good)
        self.assertEqual(sorted(items), sorted(e['id'] for e in good))

    def test_half_bad_is_still_a_source(self):
        items = parse([entry(1), entry(2, created=None)])
        self.assertEqual(list(items), ['m/1'])

    def test_more_than_half_bad_or_no_good_is_a_failure(self):
        for entries in ([entry(1), entry(2, created=None), entry(3, created=None)], [entry(1, created=None)], []):
            with self.subTest(len(entries)):
                with self.assertRaises(ValueError):
                    parse(entries)

    def test_aliases_do_not_count_and_negative_price_is_valid(self):
        items = parse([entry(1, pricing={'prompt': '-1', 'completion': '-1'}), entry(2, id='~a/b'), entry(3, id='~c/d')])
        self.assertEqual(list(items), ['m/1'])
        self.assertEqual(items['m/1']['prompt'], '-1')

    def test_absurd_price_is_a_bad_entry(self):
        for value in ('1e1000000', '-1e1000000', '1e-1000000', '1e300'):
            for key in ('prompt', 'completion'):
                with self.subTest(value=value, key=key):
                    pricing = dict({'prompt': '0.1', 'completion': '0.2'}, **{key: value})
                    self.assertEqual(list(parse([entry(1), entry(2, pricing=pricing)])), ['m/1'])


class AbsurdPrice(Case):
    """Одна запредельная цена не должна срывать всё обновление."""

    def test_other_data_is_still_published(self):
        self.radar.tick(NOW)
        before = self.w.history()
        self.w.models = copy.deepcopy(self.w.models)
        broken = self.w.models[0]
        broken['pricing']['prompt'] = '1e1000000'
        self.w.stars[UV] += 7
        later = NOW + timedelta(hours=6)
        self.radar.tick(later)
        after = self.w.history()
        self.assertEqual(self.radar.last_run.verdict, 'успешно')
        self.assertEqual(after['updated'], iso(later))
        self.assertEqual(after['projects'][UV]['points'][-1], [iso(later), self.w.stars[UV]])
        self.assertEqual(set(before['models']['items']) - set(after['models']['items']), {broken['id']})

    def test_absurd_price_from_old_history_does_not_break_the_page(self):
        change = {'time': iso(NOW), 'id': 'a/b', 'name': 'M', 'old': ['0.1', '0.2'], 'new': ['1e1000000', '1e-1000000']}
        self.w.seed(base(updated=iso(NOW - timedelta(hours=6)), models=models_block(changes=[change])))
        self.radar.tick(NOW)
        self.assertEqual(self.radar.last_run.verdict, 'успешно')
        self.assertIn('100000.00→—', self.page().flat('models-prices'))


class Merge(unittest.TestCase):
    def obs(self, **kw):
        o = sources.Obs()
        o.stars = {UV: 99}
        o.models = {'a/b': dict(ITEM, prompt='9', completion='9')}
        o.releases = {UV: {'tag': 'old', 'date': None}}
        o.checks = {UV: {'sig': 's-old', 'at': NOW}}
        for k, v in kw.items():
            setattr(o, k, v)
        return o

    def newer(self, delta):
        t = iso(NOW + delta)
        h = load(base(updated=t, models=models_block(checked=t, items={'a/b': dict(ITEM, prompt='1')})))
        h['projects'][UV].update(points=[[iso(NOW - timedelta(days=1)), 1], [t, 1000]], release={'tag': 'new', 'date': t},
                                 release_checked=t, release_sig='s-new')
        return h

    def test_newer_history_is_not_rolled_back(self):
        h = self.newer(timedelta(minutes=10))
        got = model.apply_obs(h, self.obs(), NOW)
        t = iso(NOW + timedelta(minutes=10))
        self.assertEqual((got['updated'], got['models']['checked']), (t, t))
        self.assertEqual(got['models']['items'], h['models']['items'])
        self.assertEqual(got['models']['changes'], [], 'обратного изменения цены нет')
        rec = got['projects'][UV]
        self.assertEqual((rec['release']['tag'], rec['release_checked'], rec['release_sig']), ('new', t, 's-new'))
        self.assertEqual([p[0] for p in rec['points']], [iso(NOW - timedelta(days=1)), iso(NOW), t])
        self.assertEqual([p[1] for p in rec['points']], [1, 99, 1000], 'наша точка встала на своё место, новая сохранена')

    def test_older_history_is_updated_normally(self):
        h = self.newer(-timedelta(hours=6))
        got = model.apply_obs(h, self.obs(), NOW)
        self.assertEqual((got['updated'], got['models']['checked']), (iso(NOW), iso(NOW)))
        self.assertEqual(got['models']['items']['a/b']['prompt'], '9')
        self.assertEqual(len(got['models']['changes']), 1)
        self.assertEqual((got['projects'][UV]['release']['tag'], got['projects'][UV]['release_sig']), ('old', 's-old'))

    def test_old_price_changes_are_dropped_without_openrouter(self):
        old = {'time': iso(NOW - timedelta(days=31)), 'id': 'a/b', 'name': 'M', 'old': ['1', '1'], 'new': ['2', '2']}
        fresh = dict(old, time=iso(NOW - timedelta(days=2)))
        h = load(base(models=models_block(changes=[old, fresh])))
        got = model.apply_obs(h, self.obs(models=None), NOW)
        self.assertEqual(got['models']['changes'], [fresh])
        self.assertEqual((got['models']['items'], got['models']['checked']), (h['models']['items'], h['models']['checked']))

    def test_old_price_changes_are_dropped_with_openrouter_too(self):
        old = {'time': iso(NOW - timedelta(days=31)), 'id': 'a/b', 'name': 'M', 'old': ['1', '1'], 'new': ['2', '2']}
        h = load(base(models=models_block(changes=[old])))
        got = model.apply_obs(h, self.obs(models=dict(h['models']['items'])), NOW)
        self.assertEqual(got['models']['changes'], [])


class MergeOnConflict(Case):
    def test_concurrent_newer_history_survives_the_retry(self):
        self.w.seed(base(updated=iso(NOW - timedelta(hours=6)), models=models_block(checked=iso(NOW - timedelta(hours=6)))))
        later = NOW + timedelta(minutes=10)
        newer = base(updated=iso(later), models=models_block(checked=iso(later), items={'a/b': dict(ITEM, prompt='7')}))
        self.w.before_ref.append(lambda: self.w.seed(newer))
        self.say('/refresh')
        got = self.w.history()
        self.assertEqual(self.w.ref_writes, 2, 'первый коммит отклонён, второй принят')
        self.assertEqual((got['updated'], got['models']['checked']), (iso(later), iso(later)))
        self.assertEqual(got['models']['items']['a/b']['prompt'], '7')
        self.assertEqual(got['models']['changes'], [])
        self.assertEqual(got['projects'][UV]['points'][-1], [iso(NOW), self.w.stars[UV]])


class RateLimitResource(unittest.TestCase):
    def collector(self, answer):
        calls = []

        def http(method, url, headers=None, body=None, timeout=30):
            calls.append(url)
            return 403, dict(answer, **{'x-ratelimit-remaining': '0'}), b'{}'

        return sources.Collector(http, [UV], {}, lambda text: None), calls

    def test_missing_resource_header_exhausts_the_requested_resource(self):
        c, calls = self.collector({})
        self.assertIsNone(c.api('https://api.github.com/search/repositories?q=x', 'search'))
        self.assertEqual(c.exhausted, {'search'})
        self.assertIsNone(c.api('https://api.github.com/repos/' + UV, 'core'))
        self.assertEqual(len(calls), 2, 'исчерпанный search не мешает core')
        self.assertEqual(c.exhausted, {'search', 'core'})

    def test_core_is_exhausted_by_a_core_request_without_header(self):
        c, calls = self.collector({})
        self.assertIsNone(c.api('https://api.github.com/repos/' + UV, 'core'))
        self.assertEqual(c.exhausted, {'core'})

    def test_resource_header_still_wins(self):
        c, _ = self.collector({'x-ratelimit-resource': 'core'})
        c.api('https://api.github.com/search/repositories?q=x', 'search')
        self.assertEqual(c.exhausted, {'core'})


class ReleaseChecksSurviveRestart(Case):
    def releases_asked(self, since):
        return [p for p in self.w.source_paths(since) if p.endswith('/releases/latest')]

    def test_unchanged_feeds_are_not_rechecked_after_restart(self):
        self.say('/refresh', now=NOW)
        saved = self.w.history()['projects']
        self.assertTrue(all(saved[n].get('release_sig') for n in PROJECTS))
        self.radar = self.start()
        n = len(self.w.requests)
        self.say('/refresh', now=NOW + timedelta(hours=1))
        self.assertEqual(self.releases_asked(n), [])
        self.assertEqual(self.w.history()['projects'][PROJECTS[0]]['release_sig'], saved[PROJECTS[0]]['release_sig'])

    def test_changed_feed_is_rechecked_after_restart(self):
        self.say('/refresh', now=NOW)
        self.radar = self.start()
        self.w.atom[PROJECTS[0]] += '<updated>2026-12-25T22:00:00Z</updated>'
        n = len(self.w.requests)
        self.say('/refresh', now=NOW + timedelta(hours=1))
        self.assertEqual(self.releases_asked(n), ['/repos/%s/releases/latest' % PROJECTS[0]])


class Untouched(unittest.TestCase):
    def test_apply_obs_does_not_change_its_input(self):
        h = load(base(models=models_block()))
        before = copy.deepcopy(h)
        model.apply_obs(h, sources.Obs(), NOW)
        self.assertEqual(h, before)


if __name__ == '__main__':
    unittest.main()

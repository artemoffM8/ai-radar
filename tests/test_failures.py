"""Частичные отказы: негодные created, сбой внутри обновления, пометки частичного отказа,
итог обновления в истории, релиз без published_at. Каждый случай — с соседним корректным."""
import unittest
from datetime import timedelta
from unittest import mock

import model
import page
import sources
from tests.acceptance.world import BOT_TOKEN, NOW, Case, iso
from tests.test_history import ITEM, UV, base, entry, load, models_block, parse

HOUR = timedelta(hours=1)


class BadCreated(unittest.TestCase):
    def test_unrepresentable_created_is_a_bad_entry(self):
        for what, created in (('миллисекунды', 1798232400000), ('отрицательное', -5), ('огромное', 1e300), ('бесконечность', float('inf'))):
            with self.subTest(what):
                items = parse([entry(1), entry(2), entry(3, created=created)])
                self.assertEqual(sorted(items), ['m/1', 'm/2'])
        self.assertEqual(list(parse([entry(1, created=1798232400)])), ['m/1'])

    def test_history_items_with_bad_created_are_an_error(self):
        for created in (1798232400000, -1, 10 ** 30):
            with self.subTest(created):
                with self.assertRaises(model.HistoryError):
                    load(base(models=models_block(items={'a/b': dict(ITEM, created=created)})))
        load(base(models=models_block(items={'a/b': dict(ITEM, created=1798232400)})))


class InternalFailure(Case):
    def broken(self):
        return mock.patch.object(page, 'render', side_effect=RuntimeError('сломалось ' + BOT_TOKEN))

    def test_scheduled_crash_counts_and_alerts_after_two(self):
        with self.broken():
            self.radar.tick(NOW)
            self.assertEqual(self.w.texts(), [])
            self.radar.tick(NOW + timedelta(hours=6))
        (alert,) = self.w.texts()
        self.assertIn('сломалось', alert)
        self.assertNotIn(BOT_TOKEN, alert)
        self.assertIn('внутренняя ошибка', self.say('/status', now=NOW + timedelta(hours=7))[0])

    def test_refresh_reports_the_crash_and_next_one_works(self):
        with self.broken():
            (answer,) = self.say('/refresh')
        self.assertIn('не опубликовано', answer)
        self.assertIn('сломалось', answer)
        self.assertNotIn(BOT_TOKEN, answer)
        self.assertIn('Обновлено', self.say('/refresh', now=NOW + HOUR)[0])


class PartialNotes(Case):
    def html(self):
        return self.w.files()['index.html'].decode('utf-8')

    def test_card_notes_do_not_borrow_other_wording(self):
        last = {'star_fail': [UV.upper()], 'release_fail': [UV]}
        rec = {'points': [[iso(NOW), 5]], 'release': {'tag': 'v1', 'date': iso(NOW)}}
        card = page.project_card(UV, rec, NOW, last)
        self.assertIn('звёзды сейчас не получены, показаны прежние', card)
        self.assertIn('релиз сейчас не проверен', card)
        for bad in ('данные устарели', 'нет данных'):
            self.assertNotIn(bad, card)
        ok = page.project_card(UV, rec, NOW, {'star_fail': ['a/b']})
        self.assertNotIn('сейчас не', ok)

    def test_page_marks_missing_stars_release_and_models(self):
        self.w.seed(base(updated=iso(NOW - 6 * HOUR), models=models_block(checked=iso(NOW - 6 * HOUR))))
        self.w.down = {'search', 'repos', 'latest'}
        self.say('/refresh')
        text = self.html()
        self.assertEqual(text.count('звёзды сейчас не получены'), 1, 'только у проекта с прежними точками')
        self.assertEqual(text.count('релиз сейчас не проверен'), 12)
        self.assertEqual(text.count('OpenRouter сейчас не ответил'), 0)
        self.w.down = {'models'}
        self.say('/refresh', now=NOW + HOUR)
        text = self.html()
        self.assertEqual(text.count('OpenRouter сейчас не ответил'), 3)
        self.assertEqual(text.count('звёзды сейчас не получены'), 0)

    def test_healthy_run_has_no_notes(self):
        self.say('/refresh')
        text = self.html()
        for note in ('сейчас не получены', 'сейчас не проверен', 'сейчас не ответил'):
            self.assertNotIn(note, text)


class LastRunInHistory(Case):
    def test_status_after_restart_has_verdict_and_failures(self):
        self.w.down = {'models'}
        self.say('/refresh')
        self.assertEqual(self.w.history()['last_run']['models_failed'], True)
        self.radar = self.start()
        (text,) = self.say('/status', now=NOW + HOUR)
        self.assertIn('25.12.2026 21:00 UTC', text)
        self.assertIn('сбой', text)
        self.assertIn('OpenRouter не ответил', text)

    def test_old_history_without_the_field_still_works(self):
        self.w.seed(base())
        self.radar = self.start()
        self.assertIn('подробностей нет', self.say('/status')[0])

    def test_field_is_optional_but_typed(self):
        self.assertNotIn('last_run', load(base()))
        good = {'time': iso(NOW), 'verdict': 'частично', 'problems': ['x'], 'star_fail': [UV], 'release_fail': [], 'models_failed': False}
        self.assertEqual(load(base(last_run=good))['last_run'], good)
        for bad in ('x', None, dict(good, time='?'), dict(good, problems='x'), dict(good, star_fail=[1]), dict(good, models_failed='no')):
            with self.subTest(bad):
                with self.assertRaises(model.HistoryError):
                    load(base(last_run=bad))

    def test_newer_foreign_summary_is_kept_and_older_replaced(self):
        mine = sources.Obs()
        mine.stars = {UV: 1}
        theirs = {'time': iso(NOW + 10 * HOUR), 'verdict': 'успешно', 'problems': [], 'star_fail': [], 'release_fail': [], 'models_failed': False}
        got = model.apply_obs(load(base(last_run=theirs)), mine, NOW)
        self.assertEqual(got['last_run'], theirs)
        older = dict(theirs, time=iso(NOW - HOUR))
        got = model.apply_obs(load(base(last_run=older)), mine, NOW)
        self.assertEqual((got['last_run']['time'], got['last_run']['models_failed']), (iso(NOW), True))


class ReleaseWithoutDate(Case):
    def rec(self):
        return self.w.history()['projects'][UV]

    def test_missing_published_at_is_a_failed_check_and_is_retried(self):
        h = base(updated=iso(NOW - 6 * HOUR))
        h['projects'][UV]['release'] = {'tag': 'old', 'date': iso(NOW - 24 * HOUR)}
        self.w.seed(h)
        good = dict(self.w.latest[UV])
        self.w.latest[UV] = {'tag_name': 'v9'}
        self.say('/refresh')
        self.assertEqual(self.rec()['release']['tag'], 'old')
        self.assertNotIn('release_checked', self.rec())
        self.assertIn('релизы не проверены', self.w.history()['last_run']['problems'][-1])
        self.w.latest[UV] = dict(good, tag_name='v10')
        self.say('/refresh', now=NOW + HOUR)
        self.assertEqual(self.rec()['release']['tag'], 'v10')
        self.assertIn('release_checked', self.rec())

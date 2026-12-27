"""Боевой цикл: getUpdates с offset, паузы при ошибках, tick без оглядки на Telegram, retry_after, журнал без ключей."""
import json
import logging
import os
from datetime import timedelta
from unittest import mock

import bot
import model
from tests.acceptance.world import BOT_TOKEN, GH_TOKEN, NOW, OWNER, Case

UV = 'astral-sh/uv'


class Mono:
    """Монотонные часы, которые двигаются руками и во сне."""

    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, log):
        def sleep(seconds):
            log.append(seconds)
            self.t += seconds
        return sleep


class Script:
    """Подставной Telegram поверх мира: getUpdates отвечает по сценарию, остальное — как в мире."""

    def __init__(self, world, steps):
        self.w, self.steps, self.calls = world, list(steps), []

    def __call__(self, method, url, headers=None, body=None, timeout=30, **kw):
        if url.endswith('/getUpdates'):
            self.calls.append(json.loads(body))
            if not self.steps:
                return 200, {}, b'{"ok":true,"result":[]}'
            step = self.steps.pop(0)
            if isinstance(step, Exception):
                raise step
            return step
        return self.w.http(method, url, headers, body, timeout)

    @property
    def done(self):
        return not self.steps


def ok(*updates):
    return 200, {}, json.dumps({'ok': True, 'result': list(updates)}).encode()


def update(uid, text, user=OWNER):
    return {'update_id': uid, 'message': {'message_id': uid, 'date': 0, 'text': text, 'from': {'id': user}, 'chat': {'id': user, 'type': 'private'}}}


class LoopTest(Case):
    def start(self):
        return None

    def run_loop(self, steps, clock_step=timedelta(minutes=1)):
        script = Script(self.w, steps)
        radar = bot.Radar(http=script, sleep=self.slept.append)
        ticks = []
        now = [NOW]

        def clock():
            now[0] += clock_step
            ticks.append(now[0])
            return now[0]

        radar.serve(clock=clock, stop=lambda: script.done)
        return radar, script, ticks

    def test_offset_moves_past_handled_updates(self):
        _, script, _ = self.run_loop([ok(update(10, '/help'), update(12, '/help')), ok(update(13, 'привет')), ok()])
        self.assertEqual([c.get('offset') for c in script.calls], [None, 13, 14])
        self.assertEqual(len(self.w.messages), 3)
        self.assertTrue(all(c['timeout'] <= 30 for c in script.calls[:3]), 'длинный опрос короче таймаута http')

    def test_stranger_in_loop_gets_silence(self):
        self.run_loop([ok(update(1, '/refresh', user=555))])
        self.assertEqual(self.w.messages, [])
        self.assertEqual(self.w.source_paths().count('/search/repositories'), 1, 'только плановое обновление при старте, /refresh чужого не сработал')
        self.assertEqual(self.w.documents, [])

    def test_pause_grows_on_errors_and_resets(self):
        _, script, _ = self.run_loop([OSError('нет связи'), (503, {}, b'oops'), (200, {}, b'not json'), OSError('снова'), ok(update(1, '/help')), OSError('x')])
        pauses = [s for s in self.slept if s != 1]
        self.assertEqual(pauses, [5, 10, 20, 40, 5])
        self.assertEqual(len(self.w.messages), 1)

    def test_pause_is_capped(self):
        self.run_loop([OSError('x')] * 8)
        self.assertEqual(max(self.slept), 60)

    def test_tick_runs_every_turn_even_when_telegram_is_down(self):
        self.w.down = {'telegram'}
        _, _, ticks = self.run_loop([OSError('x')] * 4, clock_step=timedelta(minutes=2))
        self.assertGreaterEqual(len(ticks), 4)
        self.assertEqual(len(self.w.history()['projects'][UV]['points']), 1, 'плановое обновление прошло без Telegram')

    def test_tick_error_does_not_stop_the_loop(self):
        script = Script(self.w, [ok(update(1, '/help')), ok()])
        radar = bot.Radar(http=script, sleep=self.slept.append)
        with mock.patch.object(radar, 'tick', side_effect=RuntimeError('сломалось ' + BOT_TOKEN)), self.assertLogs('ai-radar', 'WARNING') as logs:
            radar.serve(clock=lambda: NOW, stop=lambda: script.done)
        self.assertEqual(len(self.w.messages), 1)
        self.assertNotIn(BOT_TOKEN, '\n'.join(logs.output))

    def test_poison_update_is_skipped(self):
        script = Script(self.w, [ok(update(1, '/help'), update(2, '/help')), ok()])
        radar = bot.Radar(http=script, sleep=self.slept.append)
        real = radar.handle
        calls = []

        def handle(u, now):
            calls.append(u['update_id'])
            if u['update_id'] == 1:
                raise ValueError('битое ' + BOT_TOKEN)
            real(u, now)

        with mock.patch.object(radar, 'handle', handle), self.assertLogs('ai-radar', 'WARNING') as logs:
            radar.serve(clock=lambda: NOW, stop=lambda: script.done)
        self.assertEqual(calls, [1, 2])
        self.assertEqual([c.get('offset') for c in script.calls], [None, 3])
        self.assertNotIn(BOT_TOKEN, '\n'.join(logs.output))

    def test_retry_after_is_respected(self):
        answers = [(429, {}, b'{"ok":false,"error_code":429,"parameters":{"retry_after":7}}')]
        real = self.w.http

        def http(method, url, headers=None, body=None, timeout=30, **kw):
            if url.endswith('/sendMessage') and answers:
                return answers.pop(0)
            return real(method, url, headers, body, timeout)

        radar = bot.Radar(http=http, sleep=self.slept.append)
        self.assertTrue(radar.say('привет'))
        self.assertEqual(self.slept, [7])
        self.assertEqual(self.w.texts(), ['привет'])

    def limited_radar(self, wait):
        """Radar, у которого sendMessage отвечает 429 с retry_after=wait, пока limit['on']; sent — попытки sendMessage."""
        limit, sent = {'on': True}, []
        real = self.w.http
        answer = ('{"ok":false,"error_code":429,"parameters":{"retry_after":%s}}' % wait).encode()

        def http(method, url, headers=None, body=None, timeout=30, **kw):
            if url.endswith('/sendMessage'):
                sent.append(url)
                if limit['on']:
                    if limit.get('once'):
                        limit['on'] = False
                    return 429, {}, answer
            return real(method, url, headers, body, timeout)

        return bot.Radar(http=http, sleep=self.slept.append), limit, sent

    def test_retry_after_up_to_a_minute_is_slept_in_full(self):
        radar, limit, sent = self.limited_radar(60)
        limit['once'] = True
        self.assertTrue(radar.say('ок'))
        self.assertEqual((self.slept, len(sent)), ([60], 2), 'ждём ровно столько, сколько сказал Telegram')
        self.assertEqual(self.w.texts(), ['ок'])

    def test_long_retry_after_mutes_telegram_and_alert_goes_once_after_it(self):
        radar, limit, sent = self.limited_radar(500)
        mono = Mono()
        radar.monotonic = mono
        radar.attempted = model.slot_start(NOW)    # плановое обновление здесь не нужно
        radar.outbox.append(('alert', 'тревога'))
        radar.alert = 'queued'
        radar.tick(NOW)
        self.assertEqual((self.slept, len(sent)), ([], 1), 'длинное ожидание не засыпаем и не повторяем')
        mono.t = 499
        radar.tick(NOW + timedelta(seconds=499))
        self.assertIsNone(radar.telegram('getUpdates', {'timeout': 1}), 'getUpdates тоже нельзя')
        self.assertEqual(len(sent), 1)
        self.assertEqual(self.w.texts(), [])
        limit['on'] = False
        mono.t = 501
        radar.tick(NOW + timedelta(seconds=501))
        radar.tick(NOW + timedelta(seconds=560))
        self.assertEqual(self.w.texts(), ['тревога'])
        self.assertEqual(radar.alert, 'sent')

    def test_loop_does_not_poll_telegram_while_muted_but_keeps_ticking(self):
        script = Script(self.w, [ok()])
        mono = Mono()
        radar = bot.Radar(http=script, sleep=mono.sleep(self.slept), monotonic=mono)
        radar.mute_until = mono() + 300
        ticks = []
        now = [NOW]

        def clock():
            now[0] += timedelta(minutes=1)
            ticks.append(now[0])
            return now[0]

        radar.serve(clock=clock, stop=lambda: script.done)
        self.assertEqual(len(script.calls), 1)
        self.assertGreaterEqual(len(ticks), 5, 'расписание шло, пока Telegram молчал')
        self.assertEqual(len(self.w.history()['projects'][UV]['points']), 1)

    def test_retry_after_counts_from_the_answer_not_from_the_start(self):
        mono = Mono()

        def slow(method, url, headers=None, body=None, timeout=30, **kw):
            mono.t += 50   # долгий запрос, ответ пришёл на 50-й секунде
            return 429, {}, b'{"ok":false,"error_code":429,"parameters":{"retry_after":100}}'

        radar = bot.Radar(http=slow, sleep=self.slept.append, monotonic=mono)
        self.assertFalse(radar.say('x'))
        mono.t = 120
        self.assertTrue(radar.muted(), 'от начала запроса срок уже прошёл бы')
        mono.t = 151
        self.assertFalse(radar.muted())

    def test_errors_without_retry_after_are_not_retried(self):
        calls = []

        def http(method, url, headers=None, body=None, timeout=30, **kw):
            calls.append(url)
            return 400, {}, b'{"ok":false,"error_code":400,"description":"Bad Request"}'

        radar = bot.Radar(http=http, sleep=self.slept.append)
        self.assertFalse(radar.say('x'))
        self.assertEqual((len(calls), self.slept), (1, []))

    def test_exception_texts_with_token_never_reach_the_log(self):
        def http(method, url, *a, **k):
            raise OSError('не достучаться до ' + url)

        radar = bot.Radar(http=http, sleep=self.slept.append)
        with self.assertLogs('ai-radar', 'WARNING') as logs:
            self.assertFalse(radar.say('x'))
        self.assertTrue(logs.output)
        self.assertNotIn(BOT_TOKEN, '\n'.join(logs.output))
        self.assertNotIn('987654', '\n'.join(logs.output))

    def test_startup_line_has_no_secrets(self):
        with mock.patch.object(bot.Radar, 'serve', lambda self: None), self.assertLogs('ai-radar', 'INFO') as logs, \
                mock.patch.object(logging, 'basicConfig'):
            self.assertEqual(bot.main(), 0)
        text = '\n'.join(logs.output)
        self.assertIn('ai-radar запущен', text)
        for secret in (BOT_TOKEN, GH_TOKEN, str(OWNER)):
            self.assertNotIn(secret, text)

    def test_main_refuses_without_keys(self):
        with mock.patch.dict(os.environ, {'BOT_TOKEN': ''}), self.assertLogs('ai-radar', 'ERROR'):
            self.assertEqual(bot.main(), 2)

    def test_radar_construction_makes_no_requests(self):
        radar = bot.Radar(http=self.w.http)
        self.assertEqual(self.w.requests, [])
        self.assertEqual(radar.owner, OWNER)

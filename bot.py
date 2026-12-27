"""ai-radar: страница с графиками и бот-пульт в Telegram. Один процесс: python3 -B bot.py"""
import json
import logging
import math
import os
import re
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path

import model
import net
import page
from model import UTC, fmt_dt, iso, parse_iso
from publish import PublishError, Publisher
from sources import NAME, UA, Collector, Obs

LINK = 'https://artemoffm8.github.io/ai-radar/'
REFRESH_GAP = 300
ATTEMPTS = 5
POLL_SECONDS = 25
ERROR_PAUSE = (5, 60)
SHORT_WAIT = 60          # retry_after до этого числа секунд можно проспать
HELP = ('Команды:\n/status — когда и чем кончилось последнее обновление\n'
        '/refresh — обновить сейчас (не чаще раза в 5 минут)\n/help — эта справка')
log = logging.getLogger('ai-radar')


def read_projects(path=None):
    path = Path(path) if path else Path(__file__).resolve().parent / 'projects.txt'
    names = []
    for line in path.read_text(encoding='utf-8').splitlines():
        line = line.strip()
        if line and not line.startswith('#') and NAME.fullmatch(line) and line not in names:
            names.append(line)
    return names


class Run:
    """Итог одного обновления."""

    def __init__(self, now, obs):
        self.now, self.obs = now, obs
        self.error = None       # сбой публикации или внутренняя ошибка
        self.internal = False
        self.published = False
        self.html = None        # страница (без GITHUB_TOKEN)

    @property
    def problems(self):
        out = model.problems(self.obs)
        if self.error:
            out.append(('внутренняя ошибка: ' if self.internal else 'сбой публикации: ') + self.error)
        return out

    @property
    def failed(self):
        return model.verdict(self.obs, self.error) == 'сбой'

    @property
    def verdict(self):
        return model.verdict(self.obs, self.error)


class Radar:
    def __init__(self, http=None, sleep=time.sleep, monotonic=time.monotonic):
        self.http, self.sleep, self.monotonic = http or net.http, sleep, monotonic
        self.bot = os.environ.get('BOT_TOKEN', '').strip()
        self.github = os.environ.get('GITHUB_TOKEN', '').strip()
        try:
            self.owner = int(os.environ.get('OWNER_CHAT_ID', '').strip())
        except ValueError:
            self.owner = None
        self.projects = read_projects()
        self.publisher = Publisher(self.http, self.github) if self.github else None
        self.hist = model.empty_history()      # без GITHUB_TOKEN история только в памяти
        self.updated = None                    # время последнего обновления данных
        self.loaded = False                    # история прочитана (или читать нечего)
        self.disk_updated = None               # «updated» из истории, прочитанной при старте
        self.reconciled = False                # первая сверка с историей после старта уже была
        self.releases = {}                     # состояние проверок релизов
        self.last_run = None
        self.last_refresh = None
        self.attempted = None                  # плановый час, который уже пробовали
        self.streak, self.alert, self.outbox = 0, None, []
        self.saved = None                      # итог последнего обновления из history.json
        self.mute_until = None                 # по монотонным часам: раньше в Telegram не обращаться

    # --- журнал без ключей ---
    def scrub(self, text):
        text = str(text)
        for secret in (self.bot, self.github):
            if secret:
                text = text.replace(secret, '***')
        return re.sub(r'bot\d+:[\w-]+', 'bot***', text)

    def note(self, text):
        log.warning('%s', self.scrub(text))

    # --- Telegram ---
    def telegram(self, method, payload=None, files=None, timeout=30):
        """dict ответа при ok, иначе None. retry_after уважается."""
        if not self.bot:
            return None
        url = 'https://api.telegram.org/bot%s/%s' % (self.bot, method)
        if files:
            boundary = uuid.uuid4().hex
            body = b''
            for key, value in (payload or {}).items():
                body += ('--%s\r\nContent-Disposition: form-data; name="%s"\r\n\r\n%s\r\n' % (boundary, key, value)).encode('utf-8')
            for key, (filename, data, ctype) in files.items():
                body += ('--%s\r\nContent-Disposition: form-data; name="%s"; filename="%s"\r\nContent-Type: %s\r\n\r\n'
                         % (boundary, key, filename, ctype)).encode('utf-8') + data + b'\r\n'
            body += ('--%s--\r\n' % boundary).encode('ascii')
            headers = {'Content-Type': 'multipart/form-data; boundary=' + boundary}
        else:
            body = json.dumps(payload or {}).encode('utf-8')
            headers = {'Content-Type': 'application/json'}
        headers['User-Agent'] = UA
        for _ in range(3):
            if self.muted():
                return None
            try:
                status, _, raw = self.http('POST', url, headers=headers, body=body, timeout=timeout)
            except OSError as exc:
                self.note('Telegram %s: сеть: %s' % (method, exc))
                return None
            try:
                data = json.loads(raw.decode('utf-8'))
            except ValueError:
                data = None
            if isinstance(data, dict) and data.get('ok') is True:
                return data
            params = data.get('parameters') if isinstance(data, dict) else None
            wait = params.get('retry_after') if isinstance(params, dict) else None
            if status == 429 or wait is not None:
                wait = wait if isinstance(wait, (int, float)) and not isinstance(wait, bool) and wait > 0 else 1
                if wait <= SHORT_WAIT:
                    self.sleep(wait)
                    continue
                self.mute_until = max(self.monotonic() + wait, self.mute_until or 0)
                self.note('Telegram %s: retry_after %s с, до этого срока в Telegram не обращаюсь' % (method, wait))
                return None
            self.note('Telegram %s: ответ %s' % (method, status))
            return None
        self.note('Telegram %s: слишком много ожиданий retry_after' % method)
        return None

    def muted(self):
        return self.mute_until is not None and self.monotonic() < self.mute_until

    def say(self, text):
        return self.telegram('sendMessage', {'chat_id': self.owner, 'text': text[:4096]}) is not None

    def flush(self):
        """Недоставленные уведомления уходят по одному и по порядку; сообщение отправлено, только если Telegram ответил ok."""
        while self.outbox:
            kind, text = self.outbox[0]
            if not self.say(text):
                return
            self.outbox.pop(0)
            if kind == 'alert':
                self.alert = 'sent'

    # --- данные ---
    def ensure_loaded(self):
        if self.loaded:
            return
        if not self.publisher:
            self.loaded = True
            return
        try:
            _, _, hist = self.publisher.read()
        except PublishError as exc:
            self.note('история не прочитана: %s' % self.scrub(exc))
            return                          # загрузкой не считается: следующий вызов попробует снова
        self.loaded = True
        self.disk_updated = parse_iso(hist.get('updated')) if hist else None
        if self.disk_updated and (self.updated is None or self.disk_updated > self.updated):
            self.updated = self.disk_updated
        self.saved = hist.get('last_run') if hist else None
        self.restore_checks(hist)

    def restore_checks(self, hist):
        """Состояние проверок релизов (подпись ленты и время проверки) из history.json."""
        recs = dict((k.lower(), v) for k, v in (hist or {}).get('projects', {}).items())
        for name in self.projects:
            rec = recs.get(name.lower()) or {}
            at = parse_iso(rec.get('release_checked'))
            if at and name not in self.releases:
                self.releases[name] = {'sig': rec.get('release_sig'), 'at': at}

    def update(self, now):
        """Опросить источники и сохранить: в gh-pages (с GITHUB_TOKEN) или в память. Любой сбой — в итоге, не исключением."""
        run = Run(now, Obs())
        try:
            run.obs = obs = Collector(self.http, self.projects, self.releases, self.note).collect(now)
            if self.publisher:
                if obs.any:
                    try:
                        hist = self.publish(obs, now)
                        run.published = True
                        self.updated = parse_iso(hist.get('updated'))
                    except PublishError as exc:
                        run.error = self.scrub(exc)
                        self.note('публикация не удалась: %s' % run.error)
            else:
                hist = model.apply_obs(self.hist, obs, now)
                run.html = page.render(hist, self.projects, now)
                self.hist = hist
                self.updated = parse_iso(hist.get('updated'))
            if run.published or not self.publisher:
                self.releases.update(obs.checks)
        except Exception as exc:
            run.error, run.internal = self.scrub('%s: %s' % (type(exc).__name__, exc)), True
            self.note('обновление: %s' % run.error)
        if run.published or not self.publisher:
            self.loaded = True
        self.last_run = run
        return run

    def publish(self, obs, now):
        for _ in range(ATTEMPTS):
            head, tree, base = self.publisher.read()
            hist = model.apply_obs(base or model.empty_history(), obs, now)
            files = {'index.html': page.render(hist, self.projects, now).encode('utf-8'),
                     'history.json': model.dump_history(hist), '.nojekyll': b''}
            if self.publisher.push(head, tree, files, 'Обновление данных: ' + fmt_dt(now)):
                return hist
        raise PublishError('конфликт при записи gh-pages, %d попыток' % ATTEMPTS)

    # --- расписание ---
    def tick(self, now):
        self.flush()
        slot = model.slot_start(now)
        if self.attempted == slot:
            return
        self.ensure_loaded()
        if not self.reconciled:      # один раз после старта: этот час уже отработан по истории, прочитанной при старте
            self.reconciled = True
            if self.disk_updated is not None and self.disk_updated >= slot:
                self.attempted = slot
                return
        self.attempted = slot
        run = self.update(now)
        if run.failed:
            self.streak += 1
            if self.streak >= 2 and self.alert is None:
                self.alert = 'queued'
                self.outbox.append(('alert', 'ai-radar: два плановых обновления подряд не удались. %s. Дальше молчу до восстановления. /status — подробности.'
                                    % '; '.join(run.problems)))
        else:
            self.streak = 0
            if self.alert == 'sent':
                self.outbox.append(('recovery', 'ai-radar: плановое обновление снова проходит. %s' % LINK))
            elif self.alert == 'queued':
                self.outbox = [x for x in self.outbox if x[0] != 'alert']
            self.alert = None
        self.flush()

    # --- команды ---
    def handle(self, update, now):
        msg = update.get('message') if isinstance(update, dict) else None
        if not isinstance(msg, dict) or self.owner is None:
            return
        chat, sender, text = msg.get('chat'), msg.get('from'), msg.get('text')
        if not isinstance(chat, dict) or not isinstance(sender, dict) or not isinstance(text, str):
            return
        if chat.get('id') != self.owner or sender.get('id') != self.owner or chat.get('type') != 'private':
            return
        words = text.split()
        command = words[0].split('@')[0].lower() if words else ''
        if command == '/status':
            self.say(self.status())
        elif command == '/refresh':
            self.refresh(now)
        else:
            self.say(HELP)

    def status(self):
        self.ensure_loaded()
        run, lines = self.last_run, []
        if run:
            lines.append('Последнее обновление: %s — %s' % (fmt_dt(run.now), run.verdict))
            lines += ['• ' + p for p in run.problems]
        elif self.saved:
            lines.append('Последнее обновление: %s — %s' % (fmt_dt(parse_iso(self.saved['time'])), self.saved['verdict']))
            lines += ['• ' + p for p in self.saved['problems']]
        elif self.updated:
            lines.append('Последнее обновление: %s (после перезапуска подробностей нет)' % fmt_dt(self.updated))
        else:
            lines.append('Обновлений с запуска ещё не было.')
        if self.updated and (run or self.saved):
            lines.append('Данные на: %s' % fmt_dt(self.updated))
        if not self.publisher:
            lines.append('Публикация выключена (нет GITHUB_TOKEN): страница приходит файлом по /refresh.')
        lines.append('Страница: ' + LINK)
        return '\n'.join(lines)

    def refresh(self, now):
        last = self.last_refresh
        if last is not None and 0 <= (now - last).total_seconds() < REFRESH_GAP:
            left = math.ceil(REFRESH_GAP - (now - last).total_seconds())
            self.say('Обновлять можно раз в 5 минут. Подождите ещё %d с (около %d мин).' % (left, math.ceil(left / 60)))
            return
        self.last_refresh = now
        self.ensure_loaded()
        run = self.update(now)
        report = '; '.join(run.problems)
        if self.publisher:
            if run.published:
                self.say('Обновлено (%s). Страница: %s%s' % (run.verdict, LINK, '\n' + report if report else ''))
            else:
                self.say('Обновление не опубликовано: %s. Страница не изменилась.' % (run.error or report or 'нет данных'))
            return
        if run.html is None:
            self.say('Обновление не удалось: %s.' % (run.error or report or 'нет данных'))
            return
        name = 'ai-radar-%s.html' % now.astimezone(UTC).strftime('%Y%m%d-%H%M')
        caption = 'Страница на %s (%s). Публикация выключена.%s' % (fmt_dt(now), run.verdict, '\n' + report if report else '')
        sent = self.telegram('sendDocument', {'chat_id': self.owner, 'caption': caption[:1000]},
                             {'document': (name, run.html.encode('utf-8'), 'text/html; charset=utf-8')}, timeout=60)
        if sent is None:
            self.note('страницу не удалось отправить файлом')

    # --- боевой цикл ---
    def serve(self, clock=None, stop=None):
        clock = clock or (lambda: datetime.now(UTC))
        stop = stop or (lambda: False)
        offset, pause = None, 0
        while not stop():
            try:
                self.tick(clock())
            except Exception as exc:
                self.note('tick: %s: %s' % (type(exc).__name__, exc))
            if self.muted():   # цикл и расписание живут, а в Telegram — ни одного запроса до срока
                self.sleep(min(max(math.ceil(self.mute_until - self.monotonic()), 1), SHORT_WAIT))
                continue
            started = self.monotonic()
            payload = {'timeout': POLL_SECONDS, 'allowed_updates': ['message']}
            if offset is not None:
                payload['offset'] = offset
            data = self.telegram('getUpdates', payload, timeout=POLL_SECONDS + 15)
            result = data.get('result') if data else None
            if not isinstance(result, list):
                pause = ERROR_PAUSE[0] if not pause else min(pause * 2, ERROR_PAUSE[1])
                self.sleep(pause)
                continue
            pause = 0
            for update in result:
                uid = update.get('update_id') if isinstance(update, dict) else None
                if isinstance(uid, int):
                    offset = max(offset or 0, uid + 1)
                try:
                    self.handle(update, clock())
                except Exception as exc:
                    self.note('обновление %s: %s: %s' % (uid, type(exc).__name__, exc))
            if not result and self.monotonic() - started < 1:
                self.sleep(1)


def main():
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format='%(asctime)s %(levelname)s %(message)s')
    radar = Radar()
    if not radar.bot or radar.owner is None:
        log.error('нужны переменные окружения BOT_TOKEN и OWNER_CHAT_ID')
        return 2
    log.info('ai-radar запущен: проектов %d, публикация %s, владелец задан', len(radar.projects),
             'включена' if radar.publisher else 'выключена (нет GITHUB_TOKEN)')
    try:
        radar.serve()
    except KeyboardInterrupt:
        log.info('ai-radar остановлен')
    return 0


if __name__ == '__main__':
    sys.exit(main())

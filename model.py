"""История (history.json), модели OpenRouter и работа со временем."""
import copy
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

UTC = timezone.utc
SLOT = timedelta(hours=6)
STALE_AFTER = timedelta(hours=13)
KEEP = timedelta(days=30)
WEEK = timedelta(days=7)
MONTH_DAY_FMT = '%d.%m.%Y'
NBSP = '\u00a0'
MAX_ORDER = 15           # порядок цены по модулю: 1e1000000 срывает расчёт, а 1e-1000000 даёт миллион знаков


class HistoryError(Exception):
    pass


# --- время ---
def iso(t):
    return t.astimezone(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')


def parse_iso(s):
    if not isinstance(s, str):
        return None
    try:
        t = datetime.fromisoformat(s.strip().replace('Z', '+00:00'))
    except ValueError:
        return None
    return t.replace(tzinfo=UTC) if t.tzinfo is None else t.astimezone(UTC)


def fmt_dt(t):
    return t.astimezone(UTC).strftime('%d.%m.%Y %H:%M UTC')


def fmt_date(t):
    return t.astimezone(UTC).strftime(MONTH_DAY_FMT)


def slot_start(now):
    now = now.astimezone(UTC)
    return now.replace(hour=now.hour // 6 * 6, minute=0, second=0, microsecond=0)


def next_slot(now):
    return slot_start(now) + SLOT


# --- числа ---
def dec(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        d = Decimal(str(value).strip())
    except InvalidOperation:
        return None
    if not d.is_finite() or (d and abs(d.adjusted()) > MAX_ORDER):
        return None
    return d


def per_million(value):
    """Цена за токен → «$ за 1 млн токенов» с десятичной точкой, не меньше двух знаков."""
    d = dec(value)
    if d is None:
        return '—'
    text = format((d * 1000000).normalize(), 'f')
    if '.' not in text:
        return text + '.00'
    whole, frac = text.split('.')
    return '%s.%s' % (whole, frac.ljust(2, '0'))


def group(n):
    return format(n, ',').replace(',', NBSP)


# --- пустая и чистая история ---
def empty_history():
    return {'version': 1, 'projects': {}}


def _int(v):
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def _price(v):
    return None if v is None else str(v)


def _bad(what):
    raise HistoryError('history.json: поле %s неверного типа' % what)


def _is_time(v):
    return v is None or parse_iso(v) is not None


def ts_ok(v):
    """created — метка времени, которую можно представить датой (не отрицательная, не миллисекунды)."""
    if not isinstance(v, (int, float)) or isinstance(v, bool) or v < 0:
        return False
    try:
        datetime.fromtimestamp(v, UTC)
    except (OverflowError, OSError, ValueError):
        return False
    return True


def _is_price(v):
    return v is None or isinstance(v, str)


def _clean_points(name, rec):
    if 'points' not in rec:
        return []
    if not isinstance(rec['points'], list):
        _bad('%s.points' % name)
    points = []
    for p in rec['points']:
        if not (isinstance(p, (list, tuple)) and len(p) >= 2 and isinstance(p[0], str) and parse_iso(p[0])
                and _int(p[1]) is not None and p[1] >= 0):
            _bad('%s.points[]' % name)
        points.append([iso(parse_iso(p[0])), p[1]])
    points.sort(key=lambda p: p[0])
    return points


def _clean_release(name, rec):
    rel = rec.get('release')
    if rel is None:
        return None
    if not (isinstance(rel, dict) and isinstance(rel.get('tag'), str) and rel['tag'] and _is_time(rel.get('date'))):
        _bad('%s.release' % name)
    out = dict(rel)
    if rel.get('date') is not None:
        out['date'] = iso(parse_iso(rel['date']))
    return out


def _clean_models(m):
    for key in ('since', 'checked'):
        if not _is_time(m.get(key)):
            _bad('models.' + key)
    raw_items = m.get('items', {})
    raw_changes = m.get('changes', [])
    if not isinstance(raw_items, dict):
        _bad('models.items')
    if not isinstance(raw_changes, list):
        _bad('models.changes')
    items = {}
    for mid, it in raw_items.items():
        if not isinstance(it, dict):
            _bad('models.items.' + mid)
        if '~' in mid:
            continue
        if (not isinstance(it.get('name', ''), str) or ('created' in it and (_int(it['created']) is None or not ts_ok(it['created'])))
                or not _is_price(it.get('prompt')) or not _is_price(it.get('completion'))
                or not isinstance(it.get('free', False), bool)):
            _bad('models.items.' + mid)
        item = dict(it)
        item.update(name=it.get('name') or mid, created=it.get('created', 0), prompt=it.get('prompt'),
                    completion=it.get('completion'), free=it.get('free', False))
        items[mid] = item
    changes = []
    for c in raw_changes:
        if not (isinstance(c, dict) and isinstance(c.get('time'), str) and parse_iso(c['time']) and isinstance(c.get('id'), str)
                and isinstance(c.get('name', ''), str)
                and all(isinstance(c.get(k), list) and len(c[k]) == 2 and all(_is_price(x) for x in c[k]) for k in ('old', 'new'))):
            _bad('models.changes[]')
        if '~' in c['id']:
            continue
        change = dict(c)
        change.update(time=iso(parse_iso(c['time'])), name=c.get('name') or c['id'], old=list(c['old']), new=list(c['new']))
        changes.append(change)
    out = dict(m)
    out.update(items=items, changes=changes)
    return out


def _clean_last_run(rec):
    if not (isinstance(rec, dict) and isinstance(rec.get('time'), str) and parse_iso(rec['time'])):
        _bad('last_run')
    out = dict(rec)
    out['time'] = iso(parse_iso(rec['time']))
    if not isinstance(rec.get('verdict', ''), str) or not isinstance(rec.get('models_failed', False), bool):
        _bad('last_run')
    out.update(verdict=rec.get('verdict', ''), models_failed=rec.get('models_failed', False))
    for key in ('problems', 'star_fail', 'release_fail'):
        v = rec.get(key, [])
        if not (isinstance(v, list) and all(isinstance(x, str) for x in v)):
            _bad('last_run.' + key)
        out[key] = list(v)
    return out


def clean(data):
    """Проверяет прочитанное и приводит к ожидаемым типам. Отсутствующее поле — не ошибка,
    присутствующее неверного типа — HistoryError (иначе следующая публикация затёрла бы историю). Лишние поля сохраняются."""
    if not _is_time(data.get('updated')):
        _bad('updated')
    out = dict(data)
    raw = data.get('projects', {})
    if not isinstance(raw, dict):
        _bad('projects')
    projects = {}
    for name, rec in raw.items():
        if not isinstance(rec, dict):
            _bad('projects.' + name)
        if not _is_time(rec.get('release_checked')) or not (rec.get('release_sig') is None or isinstance(rec['release_sig'], str)):
            _bad('%s.release_checked' % name)
        item = dict(rec)
        item['points'] = _clean_points(name, rec)
        item['release'] = _clean_release(name, rec)
        projects[name] = item
    out['projects'] = projects
    if 'models' in data:
        if not isinstance(data['models'], dict):
            _bad('models')
        out['models'] = _clean_models(data['models'])
    if 'last_run' in data:
        out['last_run'] = _clean_last_run(data['last_run'])
    return out


def load_history(raw):
    try:
        data = json.loads(raw.decode('utf-8'))
    except (ValueError, UnicodeDecodeError):
        raise HistoryError('history.json не разобрать') from None
    if not isinstance(data, dict) or data.get('version') != 1:
        raise HistoryError('history.json неизвестного формата')
    return clean(data)


def dump_history(hist):
    return json.dumps(hist, ensure_ascii=False, separators=(',', ':')).encode('utf-8')


# --- модели ---
def _leaves(value, key=''):
    if isinstance(value, dict):
        for k, v in value.items():
            if 'tokens' not in str(k):
                yield from _leaves(v, k)
    elif isinstance(value, list):
        for v in value:
            yield from _leaves(v, key)
    elif value is not None:
        yield value


def is_free(pricing):
    """Бесплатна, только если все цены в pricing равны 0 (платный запрос — не бесплатная)."""
    if not isinstance(pricing, dict) or 'prompt' not in pricing or 'completion' not in pricing:
        return False
    values = [dec(v) for v in _leaves(pricing)]
    return all(d is not None and d == 0 for d in values)


def _valid_entry(m):
    """Годная запись: есть created (число) и pricing.prompt/pricing.completion (числовые строки)."""
    pricing = m.get('pricing')
    created = m.get('created')
    return (isinstance(pricing, dict)
            and ts_ok(created)
            and all(isinstance(pricing.get(k), str) and dec(pricing[k]) is not None for k in ('prompt', 'completion')))


def parse_models(body):
    """Ответ OpenRouter → {id: описание}. Негодные записи пропускаются; если их больше половины или годных нет —
    ValueError (сбой источника, а не «моделей нет»)."""
    data = json.loads(body.decode('utf-8'))
    if not isinstance(data, dict) or not isinstance(data.get('data'), list):
        raise ValueError('нет списка data')
    items, bad = {}, 0
    for m in data['data']:
        if isinstance(m, dict) and isinstance(m.get('id'), str) and '~' in m['id']:
            continue   # псевдоним: не показывается и не считается
        if not (isinstance(m, dict) and isinstance(m.get('id'), str) and m['id'] and _valid_entry(m)):
            bad += 1
            continue
        pricing = m['pricing']
        items[m['id']] = {'name': str(m.get('name') or m['id']), 'created': int(m['created']),
                          'prompt': pricing['prompt'], 'completion': pricing['completion'], 'free': is_free(pricing)}
    if not items:
        raise ValueError('нет годных записей моделей')
    if bad * 2 > bad + len(items):
        raise ValueError('негодных записей моделей: %d из %d' % (bad, bad + len(items)))
    return items


def price_changes(old, new, now):
    out = []
    for mid, n in new.items():
        o = old.get(mid)
        if not o:
            continue
        values = [dec(x) for x in (o['prompt'], o['completion'], n['prompt'], n['completion'])]
        if any(v is None or v < 0 for v in values):   # цена -1 — плавающая
            continue
        if values[0] != values[2] or values[1] != values[3]:
            out.append({'time': iso(now), 'id': mid, 'name': n['name'],
                        'old': [o['prompt'], o['completion']], 'new': [n['prompt'], n['completion']]})
    return out


# --- итог обновления ---
def problems(obs):
    out = []
    if not obs.stars:
        out.append('GitHub не ответил')
    elif obs.star_fail:
        out.append('нет данных по проектам: ' + ', '.join(obs.star_fail))
    if obs.models is None:
        out.append('OpenRouter не ответил')
    if obs.release_fail:
        out.append('релизы не проверены: ' + ', '.join(obs.release_fail))
    return out


def verdict(obs, error=None):
    failed = not obs.stars or obs.models is None or bool(error)
    return 'сбой' if failed else 'частично' if (problems(obs) or error) else 'успешно'


# --- слияние наблюдения с историей ---
def _key(projects, name):
    return next((k for k in projects if k.lower() == name.lower()), name)


def thin(points, now):
    """Точки старше 30 дней — по одной в день UTC (последняя за день)."""
    border = iso(now - KEEP)
    last_of_day = {}
    for p in points:
        if p[0] < border:
            last_of_day[p[0][:10]] = p
    return sorted(last_of_day.values(), key=lambda p: p[0]) + [p for p in points if p[0] >= border]


def _newer(value, now):
    t = parse_iso(value)
    return t is not None and t > now


def apply_obs(hist, obs, now):
    """Накладывает наблюдение на историю (копия). Сбойные части не трогают прежние данные.
    Если история новее нашего наблюдения (конфликт при публикации), новое не откатывается назад."""
    hist = copy.deepcopy(hist)
    hist['version'] = 1
    projects = hist.setdefault('projects', {})
    stamp = iso(now)
    for name, stars in obs.stars.items():
        rec = projects.setdefault(_key(projects, name), {'points': [], 'release': None})
        rec['points'] = [p for p in rec.get('points', []) if p[0] != stamp] + [[stamp, stars]]
        rec['points'].sort(key=lambda p: p[0])
    for name, rel in obs.releases.items():
        rec = projects.setdefault(_key(projects, name), {'points': [], 'release': None})
        if _newer(rec.get('release_checked'), now):
            continue
        rec['release'] = rel
        rec['release_checked'] = stamp
        rec['release_sig'] = obs.checks.get(name, {}).get('sig')
    for rec in projects.values():
        rec['points'] = thin(rec.get('points', []), now)
    border = iso(now - KEEP)
    m = hist.get('models') if isinstance(hist.get('models'), dict) else None
    if obs.models is not None and not (m and _newer(m.get('checked'), now)):
        m = m or {}
        changes = [c for c in m.get('changes', []) if c['time'] >= border] + price_changes(m.get('items', {}), obs.models, now)
        m.update(since=m.get('since') or stamp, checked=stamp, items=obs.models, changes=changes)
        hist['models'] = m
    elif m is not None and 'changes' in m:
        m['changes'] = [c for c in m['changes'] if c['time'] >= border]
    last = hist.get('last_run')
    if not (isinstance(last, dict) and _newer(last.get('time'), now)):
        hist['last_run'] = {'time': stamp, 'verdict': verdict(obs), 'problems': problems(obs), 'star_fail': list(obs.star_fail),
                            'release_fail': list(obs.release_fail), 'models_failed': obs.models is None}
    if obs.any and not _newer(hist.get('updated'), now):
        hist['updated'] = stamp
    return hist

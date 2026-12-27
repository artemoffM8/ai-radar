"""Страница: один HTML-файл без внешних ресурсов. Всё содержимое есть без JavaScript."""
import html
from urllib.parse import quote

import model
from model import UTC, WEEK, fmt_date, fmt_dt, group, parse_iso, per_million

NBSP = '\u00a0'
WAIT = 'накапливаем'
STALE = 'данные устарели'
NO_DATA = 'нет данных'
SHOW = 12
TOLERANCE = model.timedelta(hours=12)

CSS = """
:root{color-scheme:light dark;--bg:#f3f4f6;--card:#ffffff;--tile:#f3f4f6;--fg:#111827;--muted:#4b5563;--line:#cbd5e1;--accent:#1d4ed8;--up:#166534;--down:#b91c1c;--warn-bg:#fef3c7;--warn-fg:#78350f;--warn-line:#d97706}
@media (prefers-color-scheme:dark){:root{--bg:#0b0f14;--card:#151b23;--tile:#1d2630;--fg:#e8edf3;--muted:#a3adba;--line:#3a4655;--accent:#8ab4ff;--up:#6ee7a0;--down:#fca5a5;--warn-bg:#3a2a05;--warn-fg:#fde68a;--warn-line:#b7791f}}
*{box-sizing:border-box;min-width:0}
[hidden]{display:none!important}
html{-webkit-text-size-adjust:100%;background:var(--bg)}
body{margin:0;padding:12px;font:16px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;color:var(--fg);background:var(--bg);overflow-wrap:anywhere;word-break:break-word}
main{max-width:960px;margin:0 auto}
a{color:var(--accent);text-underline-offset:2px}
h1{font-size:1.6rem;margin:4px 0 6px}
h2{font-size:1.2rem;margin:0 0 4px}
h3{font-size:1.05rem;margin:0 0 6px}
p{margin:0 0 8px}
.muted{color:var(--muted);font-size:.9rem}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:14px;margin:0 0 12px}
.grid{display:grid;grid-template-columns:1fr;gap:12px;margin:0 0 12px}
.grid .card{margin:0}
.big{font-size:2.1rem;line-height:1.1;font-weight:750;margin:2px 0;font-variant-numeric:tabular-nums}
.big small{font-size:.95rem;font-weight:500;color:var(--muted)}
.facts{display:grid;grid-template-columns:1fr 1fr;gap:8px;margin:10px 0}
.fact{background:var(--tile);border-radius:10px;padding:8px 10px}
.fact dt{font-size:.8rem;color:var(--muted);margin:0}
.fact dd{margin:2px 0 0;font-size:1.15rem;font-weight:650}
.fact dd.small{font-size:.95rem;font-weight:500}
.up{color:var(--up)}.down{color:var(--down)}
.banner,.stale{background:var(--warn-bg);color:var(--warn-fg);border:1px solid var(--warn-line);border-radius:10px;padding:6px 10px;margin:6px 0;font-weight:600}
figure{margin:8px 0 0}
figcaption{margin-top:2px}
svg{display:block;width:100%;height:auto;max-width:100%}
svg text{fill:var(--muted);font-size:11px;font-family:inherit}
.grid-line{stroke:var(--line);stroke-width:1}
.line{fill:none;stroke:var(--accent);stroke-width:2;stroke-linejoin:round;stroke-linecap:round}
.area{fill:var(--accent);fill-opacity:.12;stroke:none}
.dot{fill:var(--accent)}
.list{list-style:none;margin:8px 0 0;padding:0}
.list li{padding:8px 0;border-top:1px solid var(--line)}
.list li:first-child{border-top:0}
.row{display:flex;flex-wrap:wrap;gap:2px 12px}
details summary{cursor:pointer;color:var(--accent);padding:8px 0;font-weight:600}
@media (min-width:720px){body{padding:20px}.grid{grid-template-columns:1fr 1fr}}
"""

SCRIPT = ("(function(){var t=document.getElementById('updated'),s=document.getElementById('stale-live');"
          "if(!t||!s)return;var d=Date.parse(t.getAttribute('datetime'));"
          "if(d&&Date.now()-d>13*3600*1000)s.hidden=false;})();")


def esc(value):
    return html.escape(str(value), quote=True)


def gh(path):
    return 'https://github.com/' + path


def or_link(mid):
    return 'https://openrouter.ai/' + quote(mid, safe='/:')


def stale_note(t, now):
    return '<p class="stale">%s · на %s</p>' % (STALE, fmt_dt(t)) if now - t > model.STALE_AFTER else ''


def stale_sources(hist, names, now):
    """Что устарело: проекты с последней точкой старше 13 часов и модели с устаревшей проверкой."""
    lower = dict((k.lower(), v) for k, v in hist.get('projects', {}).items())
    projects = []
    for n in names:
        points = (lower.get(n.lower()) or {}).get('points') or []
        if points and now - parse_iso(points[-1][0]) > model.STALE_AFTER:
            projects.append(n)
    m = hist.get('models')
    checked = parse_iso(m.get('checked')) if isinstance(m, dict) else None
    return projects, bool(checked and m.get('items') and now - checked > model.STALE_AFTER)


def top_stale(hist, names, updated, now):
    """Пометка вверху страницы: что именно устарело (при многих проектах — число)."""
    projects, models = stale_sources(hist, names, now)
    parts = []
    if updated and now - updated > model.STALE_AFTER:
        parts.append('обновлено %s' % fmt_dt(updated))
    if projects:
        parts.append('проекты: ' + (', '.join(esc(p) for p in projects) if len(projects) <= 3 else '%d из %d' % (len(projects), len(names))))
    if models:
        parts.append('модели OpenRouter')
    return '<p class="stale">%s · %s</p>' % (STALE, ' · '.join(parts)) if parts else ''


def growth(points):
    """Рост за 7 дней от точки, ближайшей к «7 дней назад» от последней, допуск 12 часов."""
    if len(points) < 2:
        return None
    last_t, last_s = parse_iso(points[-1][0]), points[-1][1]
    target = last_t - WEEK
    best = min(points[:-1], key=lambda p: abs(parse_iso(p[0]) - target))
    if abs(parse_iso(best[0]) - target) > TOLERANCE:
        return None
    return last_s - best[1]


def signed(n):
    return ('+' if n >= 0 else '−') + group(abs(n))


def number(n):
    return group(n)


def chart(points):
    if len(points) < 2:
        return ''
    w, h, left, right, top, bottom = 320, 176, 58, 12, 10, 30
    times = [parse_iso(p[0]).timestamp() for p in points]
    values = [p[1] for p in points]
    t0, t1 = times[0], times[-1]
    lo, hi = min(values), max(values)
    span_t = (t1 - t0) or 1
    span_v = (hi - lo) or 1
    x = lambda t: left + (t - t0) / span_t * (w - left - right)
    y = lambda v: top + (hi - v) / span_v * (h - top - bottom) if hi != lo else top + (h - top - bottom) / 2
    xy = ' '.join('%.1f,%.1f' % (x(t), y(v)) for t, v in zip(times, values))
    base = h - bottom
    area = 'M%.1f,%.1f L%s L%.1f,%.1f Z' % (x(t0), base, xy.replace(' ', ' L'), x(t1), base)
    mids = [lo, (lo + hi) // 2, hi] if hi != lo else [lo]
    grid = ''.join('<line class="grid-line" x1="%d" x2="%d" y1="%.1f" y2="%.1f"/><text x="%d" y="%.1f" text-anchor="end">%s</text>'
                   % (left, w - right, y(v), y(v), left - 6, y(v) + 4, number(v)) for v in mids)
    a, b = parse_iso(points[0][0]), parse_iso(points[-1][0])
    fmt = '%d.%m %H:%M' if b - a < model.timedelta(days=2) else '%d.%m'
    axis = ('<line class="grid-line" x1="%d" x2="%d" y1="%d" y2="%d"/>'
            '<text x="%d" y="%d" text-anchor="start">%s</text><text x="%d" y="%d" text-anchor="end">%s</text>'
            % (left, w - right, base, base, left, h - 10, a.strftime(fmt), w - right, h - 10, b.strftime(fmt)))
    label = 'График звёзд: с %s по %s' % (fmt_dt(a), fmt_dt(b))
    return ('<figure><svg viewBox="0 0 %d %d" role="img" aria-label="%s">%s%s<path class="area" d="%s"/>'
            '<polyline class="line" points="%s"/><circle class="dot" cx="%.1f" cy="%.1f" r="3.5"/></svg>'
            '<figcaption class="muted">Звёзды за всё время наблюдений, даты UTC</figcaption></figure>'
            % (w, h, esc(label), grid, axis, area, xy, x(t1), y(values[-1])))


def _failed(last, key):
    v = last.get(key) if isinstance(last, dict) else None
    return {x.lower() for x in v if isinstance(x, str)} if isinstance(v, list) else set()


def project_card(name, rec, now, last=None):
    head = '<h3><a href="%s">%s</a></h3>' % (esc(gh(name)), esc(name))
    points = rec.get('points', []) if rec else []
    out = ['<article class="card" data-project="%s">' % esc(name), head]
    if points:
        t = parse_iso(points[-1][0])
        out.append('<p class="big">%s <small>звёзд</small></p><p class="muted">на %s</p>' % (number(points[-1][1]), fmt_dt(t)))
        out.append(stale_note(t, now))
        if name.lower() in _failed(last, 'star_fail'):
            out.append('<p class="muted note">звёзды сейчас не получены, показаны прежние</p>')
    else:
        out.append('<p class="big">%s</p>' % NO_DATA)
    g = growth(points)
    grow = '<dd class="muted">%s</dd>' % WAIT if g is None else '<dd class="%s">%s</dd>' % ('down' if g < 0 else 'up', signed(g))
    release = rec.get('release') if rec else None
    if release:
        when = parse_iso(release.get('date'))
        rel = '<dd class="small"><a href="%s">%s</a>%s</dd>' % (
            esc(gh('%s/releases/tag/%s' % (name, quote(release['tag'], safe='')))), esc(release['tag']),
            '<br>' + fmt_date(when) if when else '')
    elif rec and rec.get('release_checked'):
        rel = '<dd class="small">стабильных релизов нет</dd>'
    else:
        rel = '<dd class="small">%s</dd>' % NO_DATA
    out.append('<dl class="facts"><div class="fact"><dt>За 7 дней</dt>%s</div><div class="fact"><dt>Последний стабильный релиз</dt>%s</div></dl>' % (grow, rel))
    if name.lower() in _failed(last, 'release_fail'):
        out.append('<p class="muted note">релиз сейчас не проверен</p>')
    out.append(chart(points) or ('<p class="muted">График: %s</p>' % (WAIT if points else NO_DATA)))
    out.append('</article>')
    return ''.join(out)


def listing(rows):
    """rows — готовые <li>; хвост уходит под «Показать ещё», но остаётся в странице без скриптов."""
    top, rest = rows[:SHOW], rows[SHOW:]
    out = '<ul class="list">%s</ul>' % ''.join(top)
    if rest:
        out += '<details><summary>Показать ещё %d</summary><ul class="list">%s</ul></details>' % (len(rest), ''.join(rest))
    return out


def model_link(mid, name):
    return '<a href="%s">%s</a>' % (esc(or_link(mid)), esc(name))


def models_sections(m, now, failed=False):
    checked = parse_iso(m.get('checked')) if m else None
    if not m or not checked or not m.get('items'):
        empty = '<p>%s</p>' % NO_DATA
        return ''.join('<section class="card" id="%s"><h2>%s</h2>%s</section>' % (i, t, empty) for i, t in (
            ('models-new', 'Новые модели'), ('models-prices', 'Изменения цен'), ('models-free', 'Бесплатные модели')))
    meta = '<p class="muted">OpenRouter, данные на %s</p>%s' % (fmt_dt(checked), stale_note(checked, now))
    if failed:
        meta += '<p class="muted note">OpenRouter сейчас не ответил, показаны прежние данные</p>'
    items = m['items']
    new = sorted(((it['created'], mid, it) for mid, it in items.items() if it['created'] >= (now - WEEK).timestamp()), reverse=True)
    new_rows = ['<li>%s<br><span class="muted">%s</span></li>' % (model_link(mid, it['name']), fmt_date(model.datetime.fromtimestamp(c, UTC)))
                for c, mid, it in new]
    free = sorted(((it['created'], mid, it) for mid, it in items.items() if it['free']), reverse=True)
    free_rows = ['<li>%s</li>' % model_link(mid, it['name']) for _, mid, it in free]
    since = parse_iso(m.get('since')) or checked
    border = model.iso(now - WEEK)
    changes = [c for c in m.get('changes', []) if c['time'] >= border]
    changes.sort(key=lambda c: c['time'], reverse=True)
    price_rows = []
    for c in changes:
        price_rows.append('<li>%s<div class="row"><span>prompt: %s → %s</span><span>completion: %s → %s</span></div><span class="muted">%s</span></li>' % (
            model_link(c['id'], c['name']), per_million(c['old'][0]), per_million(c['new'][0]),
            per_million(c['old'][1]), per_million(c['new'][1]), fmt_dt(parse_iso(c['time']))))
    prices = ''
    if now - since < WEEK:
        prices += '<p class="muted">%s: наблюдаем с %s, полной недели ещё нет</p>' % (WAIT, fmt_dt(since))
    prices += listing(price_rows) if price_rows else '<p>За 7 дней изменений цен не было.</p>'
    return (
        '<section class="card" id="models-new"><h2>Новые модели</h2><p class="muted">появились за последние 7 дней</p>%s%s</section>'
        '<section class="card" id="models-prices"><h2>Изменения цен</h2><p class="muted">$ за 1 млн токенов, за 7 дней</p>%s%s</section>'
        '<section class="card" id="models-free"><h2>Бесплатные модели</h2><p class="muted">все цены равны 0</p>%s%s</section>'
        % (meta, listing(new_rows) if new_rows else '<p>Новых моделей нет.</p>',
           meta, prices,
           meta, listing(free_rows) if free_rows else '<p>Бесплатных моделей нет.</p>'))


def render(hist, names, now):
    updated = parse_iso(hist.get('updated'))
    projects = hist.get('projects', {})
    lower = dict((k.lower(), v) for k, v in projects.items())
    if updated:
        top = '<p>Обновлено: <time id="updated" datetime="%s">%s</time></p>' % (model.iso(updated), fmt_dt(updated))
    else:
        top = '<p>Обновлено: %s</p>' % NO_DATA
    top += top_stale(hist, names, updated, now)
    last = hist.get('last_run')
    cards = ''.join(project_card(n, lower.get(n.lower()), now, last) for n in names)
    return (
        '<!doctype html>\n<html lang="ru"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<meta name="color-scheme" content="light dark"><title>AI Radar</title><style>%s</style></head><body><main>'
        '<header class="card"><h1>AI Radar</h1>%s<p class="muted">Следующее плановое обновление: %s</p>'
        '<p class="banner" id="stale-live" hidden>%s: страница давно не обновлялась</p></header>'
        '<h2>Проекты GitHub</h2><div class="grid">%s</div>'
        '<h2>Модели OpenRouter</h2>%s'
        '<script>%s</script></main></body></html>\n'
        % (CSS, top, fmt_dt(model.next_slot(now)), STALE, cards, models_sections(hist.get('models'), now, isinstance(last, dict) and last.get('models_failed') is True), SCRIPT))

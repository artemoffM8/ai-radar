"""Страница: встроенный скрипт, контраст в обеих темах, вёрстка под телефон, длинные списки."""
import re
import unittest
from datetime import datetime, timedelta, timezone

import model
import page
from tests.acceptance.world import Page

UTC = timezone.utc
NOW = datetime(2026, 12, 25, 21, 0, tzinfo=UTC)
UV = 'astral-sh/uv'

def history(updated=NOW, count=2):
    pts = [[model.iso(NOW - timedelta(days=count - i)), 1000 + 10 * i] for i in range(count)]
    return {'version': 1, 'updated': model.iso(updated) if updated else None, 'projects': {UV: {'points': pts, 'release': None}}}


def script_of(html):
    found = re.findall(r'<script>(.*?)</script>', html, re.S)
    assert len(found) == 1
    return found[0]


class ScriptTest(unittest.TestCase):
    def html(self):
        return page.render(history(), [UV], NOW)

    def test_one_script_and_hidden_live_marker(self):
        p = Page(self.html())
        live = [a for _, a in p.tags if a.get('id') == 'stale-live']
        self.assertEqual(len(live), 1)
        self.assertIn('hidden', live[0])
        self.assertEqual(len([1 for t, _ in p.tags if t == 'script']), 1)
        self.assertNotIn('stale-live', ''.join(p.text.split()), 'скрытая пометка не видна без скрипта')

    def test_script_reads_page_time_and_uses_server_threshold(self):
        s = script_of(self.html())
        hours = model.STALE_AFTER.total_seconds() / 3600
        self.assertIn("getElementById('updated')", s)
        self.assertIn("getElementById('stale-live')", s)
        self.assertIn('%d*3600*1000' % hours, s)
        self.assertIn('.hidden=false', s)
        self.assertIn('datetime', s)
        self.assertNotRegex(s, r'(?i)https?:|fetch|XMLHttp|import\(|eval\(|document\.write|innerHTML|localStorage')
        html = self.html()
        self.assertEqual(len(re.findall(r'id="updated"', html)), 1)
        self.assertRegex(html, r'<time id="updated" datetime="2026-12-25T21:00:00Z">')

    def test_script_structure(self):
        """Скрипт не выполняем (без внешних программ): сверяем форму — один самовызывающийся блок,
        ранний выход без элементов, защита от нечитаемого времени и единственное показывающее присваивание."""
        s = script_of(self.html())
        hours = int(model.STALE_AFTER.total_seconds() // 3600)
        self.assertRegex(s, r'^\(function\(\)\{.*\}\)\(\);$')
        for opening, closing in ('()', '{}'):
            self.assertEqual(s.count(opening), s.count(closing))
        self.assertIn("var t=document.getElementById('updated'),s=document.getElementById('stale-live');", s)
        self.assertIn('if(!t||!s)return;', s)
        self.assertIn("var d=Date.parse(t.getAttribute('datetime'));", s)
        self.assertEqual(len(re.findall(r'\.hidden\s*=', s)), 1)
        self.assertIn('if(d&&Date.now()-d>%d*3600*1000)s.hidden=false;' % hours, s)

    def test_script_threshold_in_milliseconds_is_the_server_threshold(self):
        factors = re.search(r'>(\d+)\*(\d+)\*(\d+)\)', script_of(self.html())).groups()
        total = 1
        for f in factors:
            total *= int(f)
        self.assertEqual(total, int(model.STALE_AFTER.total_seconds() * 1000))


class TopStale(unittest.TestCase):
    """Пометка вверху страницы: устарели данные любого проекта или моделей, даже если общее updated свежее."""
    OLD = NOW - timedelta(hours=14)

    @staticmethod
    def fresh(**kw):
        h = history(**kw)
        h['projects'][UV]['points'][-1][0] = model.iso(NOW)
        return h

    def top(self, hist, names=(UV,)):
        html = page.render(hist, list(names), NOW)
        return re.search(r'<header.*?</header>', html, re.S).group(0)

    def test_old_project_with_fresh_updated_is_named(self):
        h = self.fresh()
        h['projects'][UV]['points'][-1][0] = model.iso(self.OLD)
        top = Page(self.top(h)).text
        self.assertIn('данные устарели', top)
        self.assertIn(UV, top)

    def test_fresh_project_and_fresh_updated_have_no_note(self):
        self.assertNotIn('данные устарели', Page(self.top(self.fresh())).text)
        self.assertNotIn('class="stale"', self.top(self.fresh()))

    def test_old_models_are_named_and_boundary_is_not_stale(self):
        h = self.fresh()
        item = {'name': 'M', 'created': 0, 'prompt': '1', 'completion': '1', 'free': False}
        h['models'] = {'since': model.iso(self.OLD), 'checked': model.iso(self.OLD), 'items': {'a/b': item}, 'changes': []}
        self.assertIn('OpenRouter', Page(self.top(h)).text)
        h['models']['checked'] = model.iso(NOW - model.STALE_AFTER)
        self.assertNotIn('данные устарели', Page(self.top(h)).text)

    def test_many_old_projects_are_counted_not_listed(self):
        names = ['o/p%d' % i for i in range(6)]
        h = {'version': 1, 'updated': model.iso(NOW), 'projects': dict((n, {'points': [[model.iso(self.OLD), 5]], 'release': None}) for n in names)}
        text = Page(self.top(h, names)).text
        self.assertIn('6 из 6', text)
        self.assertNotIn('o/p3', text)

    def test_stale_updated_keeps_its_date_and_live_marker_stays_hidden(self):
        html = page.render(self.fresh(updated=self.OLD), [UV], NOW)
        p = Page(html)
        self.assertIn('данные устарели', p.text)
        self.assertIn('25.12.2026 07:00', p.text)
        live = [a for _, a in p.tags if a.get('id') == 'stale-live']
        self.assertEqual(len(live), 1)
        self.assertIn('hidden', live[0])


class Contrast(unittest.TestCase):
    @staticmethod
    def lum(color):
        c = [int(color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        c = [x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in c]
        return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]

    def ratio(self, a, b):
        hi, lo = sorted((self.lum(a), self.lum(b)), reverse=True)
        return (hi + 0.05) / (lo + 0.05)

    def themes(self):
        css = page.CSS
        light = re.search(r':root\{([^}]*)\}', css).group(1)
        dark = re.search(r'prefers-color-scheme:dark\)\{:root\{([^}]*)\}', css).group(1)
        parse = lambda block: dict(re.findall(r'--([\w-]+):(#[0-9a-fA-F]{6})', block))
        return {'светлая': parse(light), 'тёмная': {**parse(light), **parse(dark)}}

    def test_text_contrast_in_both_themes(self):
        pairs = [('fg', 'bg'), ('fg', 'card'), ('fg', 'tile'), ('muted', 'bg'), ('muted', 'card'), ('muted', 'tile'),
                 ('accent', 'card'), ('accent', 'bg'), ('up', 'tile'), ('up', 'card'), ('down', 'card'), ('down', 'tile'), ('warn-fg', 'warn-bg')]
        for theme, colors in self.themes().items():
            for fg, bg in pairs:
                with self.subTest(theme=theme, pair=(fg, bg)):
                    self.assertGreaterEqual(self.ratio(colors[fg], colors[bg]), 4.5)

    def test_chart_line_is_visible(self):
        for theme, colors in self.themes().items():
            with self.subTest(theme):
                self.assertGreaterEqual(self.ratio(colors['accent'], colors['card']), 3)
                self.assertGreaterEqual(self.ratio(colors['line'], colors['card']), 1.3)


class Layout(unittest.TestCase):
    def test_phone_rules(self):
        css = page.CSS
        for rule in ('overflow-wrap:anywhere', 'box-sizing:border-box', '[hidden]{display:none!important}', 'grid-template-columns:1fr;'):
            self.assertIn(rule, css)
        self.assertIn('svg{display:block;width:100%;height:auto;max-width:100%}', css)
        self.assertNotRegex(css, r'(?<![\w-])width:\s*\d{3,}px')
        self.assertNotRegex(css, r'min-width:\s*\d{3,}px(?!\))')

    def test_chart_has_axis_labels_and_scales_with_the_screen(self):
        html = page.render(history(count=5), [UV], NOW)
        svg = re.search(r'<svg.*?</svg>', html, re.S).group(0)
        self.assertIn('viewBox="0 0 320 176"', svg)
        self.assertNotRegex(svg, r'<svg[^>]*\swidth=')
        labels = re.findall(r'<text[^>]*>([^<]*)</text>', svg)
        self.assertIn('1 040', labels, 'подпись верхней границы по оси звёзд')
        self.assertIn('1 000', labels)
        self.assertEqual(sum(bool(re.fullmatch(r'\d\d\.\d\d', t)) for t in labels), 2, 'подписи дат на оси времени')
        self.assertIn('aria-label', svg)

    def test_flat_series_still_draws(self):
        h = history(count=3)
        h['projects'][UV]['points'] = [[model.iso(NOW - timedelta(days=d)), 500] for d in (2, 1, 0)]
        svg = re.search(r'<svg.*?</svg>', page.render(h, [UV], NOW), re.S).group(0)
        self.assertNotIn('nan', svg.lower())
        self.assertIn('polyline', svg)

    def test_long_model_lists_collapse_but_stay_in_the_page(self):
        items = dict(('m/%d' % i, {'name': 'Модель-%d-' % i + 'x' * 120, 'created': int(NOW.timestamp()) - i, 'prompt': '0', 'completion': '0', 'free': True})
                     for i in range(40))
        h = history()
        h['models'] = {'since': model.iso(NOW - timedelta(days=30)), 'checked': model.iso(NOW), 'items': items, 'changes': []}
        html = page.render(h, [UV], NOW)
        p = Page(html)
        self.assertEqual(html.count('<details>'), 2)
        self.assertIn('Показать ещё %d' % (40 - page.SHOW), p.blocks['models-free'])
        for i in range(40):
            self.assertIn('Модель-%d-' % i, p.blocks['models-free'])
        self.assertEqual(p.blocks['models-free'].count('Модель-'), 40)

    def test_dark_and_light_both_declared(self):
        html = page.render(history(), [UV], NOW)
        self.assertIn('color-scheme:light dark', html)
        self.assertIn('prefers-color-scheme:dark', html)

    def test_no_data_page_does_not_show_zeros_or_fake_time(self):
        html = page.render(model.empty_history(), [UV], NOW)
        p = Page(html)
        self.assertIn('нет данных', p.blocks[UV].lower())
        self.assertNotRegex(p.blocks[UV], r'(?<![\d.:])0(?![\d.:])')
        self.assertNotIn('id="updated"', html)


if __name__ == '__main__':
    unittest.main()

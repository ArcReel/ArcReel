#!/usr/bin/env python3
"""拼接 _v7-src 下的分段源码，px→rem 换算，内联图片，产出单文件原型。"""
import base64, re, sys
from pathlib import Path

SRC = Path(__file__).resolve().parent
ROOT = SRC.parent
OUT = ROOT / 'arcreel-studio-glass-v7.html'
BASE = 14.0

def px2rem(css: str) -> str:
    out = []
    for line in css.splitlines():
        s = line.lstrip()
        if s.startswith('@media') or s.startswith('@container') or '/*px*/' in line:
            out.append(line); continue
        def rep(m):
            v = float(m.group(1))
            if v < 2: return m.group(0)
            r = v / BASE
            return (f'{r:.4f}'.rstrip('0').rstrip('.')) + 'rem'
        out.append(re.sub(r'(?<![\w.#-])(\d+(?:\.\d+)?)px', rep, line))
    return '\n'.join(out)

def data_uri(p: Path) -> str:
    return 'data:image/jpeg;base64,' + base64.b64encode(p.read_bytes()).decode()

imgs = {
    '__IMG_SHOT__': data_uri(SRC / 'assets/shot_e1s01.jpg'),
    '__IMG_COVER__': data_uri(SRC / 'assets/cover.jpg'),
    '__IMG_GUARD__': data_uri(SRC / 'assets/guard.jpg'),
    '__IMG_CONDUCTOR__': data_uri(SRC / 'assets/conductor.jpg'),
}

import re as _re
def _fills(svg, order):
    it = iter(order)
    return _re.sub(r'fill="#(?:111827|4848D0|FFFFFF)"', lambda m: f'fill="{next(it)}"', svg)
_st = (SRC / 'brand/logo-light.svg').read_text().strip()
_st = _re.sub(r'^<svg[^>]*>|</svg>$', '', _st)
_st = _fills(_st, ['var(--logo-ink)', 'var(--logo-mark)', '#111827']).replace('id="b"', 'id="lgs-b"').replace('url(#b)', 'url(#lgs-b)')
_an = (SRC / 'brand/logo-animated-light.svg').read_text().strip()
_an = _fills(_an, ['var(--logo-ink)'] * 3 + ['var(--logo-mark)', '#111827', '#111827'])
for k in ('b', 'm', 'l'):
    _an = _an.replace(f'id="{k}"', f'id="__P__{k}"').replace(f'url(#{k})', f'url(#__P__{k})')
_an = _an.replace('<svg ', '<svg class="logo-anim" aria-hidden="true" ', 1)
imgs['__LOGO_SYMBOL__'] = _st
imgs['__LOGO_ANIM__'] = _an

css = '\n'.join(px2rem((SRC / f).read_text()) for f in sorted(p.name for p in SRC.glob('*.css')))
js = '\n'.join((SRC / f).read_text() for f in sorted(p.name for p in SRC.glob('*.js')))
body = (SRC / '40-body.html').read_text()

html = f'''<!doctype html>
<html lang="zh-CN" data-theme="light" data-brand="arc" data-glass="std">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>ArcReel · Studio Glass V7 交互原型</title>
<meta name="description" content="ArcReel 设计语言与工作台交互定调原型（单文件，自包含）">
<style>
{css}
</style>
</head>
<body>
{body}
<script>
(() => {{
'use strict';
{js}
}})();
</script>
</body>
</html>
'''
for k, v in imgs.items():
    html = html.replace(k, v)
left = re.findall(r'__IMG_\w+__', html)
if left: sys.exit(f'unreplaced placeholders: {set(left)}')
OUT.write_text(html)
print(f'wrote {OUT} ({len(html)/1024:.0f} KB)')

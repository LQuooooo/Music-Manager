# -*- coding: utf-8 -*-
"""调色盘：预设配色方案 + 自选颜色派生整套界面变量（只依赖标准库）。

- 预设分「浅色系 / 暗色系 / CoolHue 渐变」几组，另有一张「跟随系统」；
- 「自选颜色」按用户选的颜色算出同色系的底、卡片、文字、悬停等一整组 CSS 变量；
- 这里只负责算颜色，不管界面；app.py 与 native_window.py（启动画面）共用。
"""
import colorsys

DEFAULT_ACCENT = '#e63946'
CUSTOM_ID = 'custom'

# 分组（id 与条目对应：优先取条目的 group 字段，没有则按 mode 归组）
PRESET_GROUPS = [
    {'id': 'light', 'name': '浅色系', 'desc': '素笺淡彩 · 纸面留白，淡彩点缀', 'cols': 4},
    {'id': 'dark', 'name': '暗色系', 'desc': '暗夜流光 · 夜幕为底，流光为饰', 'cols': 4},
    {'id': 'gradient', 'name': 'CoolHue 渐变', 'desc': '取自 CoolHue 的 10 组渐变 · 5 浅 5 深', 'cols': 5},
    {'id': 'auto', 'name': '自动', 'desc': '跟随系统深浅色自动切换', 'cols': 4},
]

# builtin=True：直接用页面内置的 Notion 原色（不写行内变量，保持原来的观感）
# gradient=(起, 止)：CoolHue 渐变原色，卡片缩略图与强调标记用渐变呈现
PALETTES = [
    # ---- 浅色系 ----
    {'id': 'paper', 'name': '纸白', 'mode': 'light', 'hue': 40, 'sat': 14, 'accent': DEFAULT_ACCENT, 'builtin': True},
    {'id': 'sakura', 'name': '樱语粉', 'mode': 'light', 'hue': 345, 'sat': 46, 'accent': '#d6457a'},
    {'id': 'ocean', 'name': '海盐蓝', 'mode': 'light', 'hue': 208, 'sat': 46, 'accent': '#2f7fb8'},
    {'id': 'pine', 'name': '松针绿', 'mode': 'light', 'hue': 156, 'sat': 36, 'accent': '#2f8f6b'},
    {'id': 'sand', 'name': '暖沙黄', 'mode': 'light', 'hue': 36, 'sat': 52, 'accent': '#c8862a'},
    {'id': 'lilac', 'name': '丁香紫', 'mode': 'light', 'hue': 266, 'sat': 42, 'accent': '#7a5cc4'},
    {'id': 'mist', 'name': '雾屿灰', 'mode': 'light', 'hue': 210, 'sat': 10, 'accent': '#5b6b7c'},
    # ---- 暗色系 ----
    {'id': 'ink', 'name': '墨夜', 'mode': 'dark', 'hue': 40, 'sat': 12, 'accent': DEFAULT_ACCENT, 'builtin': True},
    {'id': 'night', 'name': '暗夜蓝', 'mode': 'dark', 'hue': 214, 'sat': 50, 'accent': '#4d9fe0'},
    {'id': 'jade', 'name': '翠影', 'mode': 'dark', 'hue': 158, 'sat': 36, 'accent': '#3cb37e'},
    {'id': 'dusk', 'name': '暮紫', 'mode': 'dark', 'hue': 264, 'sat': 42, 'accent': '#9a7bea'},
    {'id': 'wine', 'name': '酒红', 'mode': 'dark', 'hue': 350, 'sat': 46, 'accent': '#e0566e'},
    {'id': 'amber', 'name': '暖棕', 'mode': 'dark', 'hue': 30, 'sat': 42, 'accent': '#d99a3c'},
    {'id': 'graphite', 'name': '石墨', 'mode': 'dark', 'hue': 220, 'sat': 10, 'accent': '#9aa7b8'},
    # ---- CoolHue 渐变（浅色 5）----
    {'id': 'ch-sky', 'name': '晴空蓝', 'mode': 'light', 'group': 'gradient', 'hue': 205, 'sat': 100,
     'accent': '#0396ff', 'gradient': ('#abdcff', '#0396ff')},
    {'id': 'ch-peach', 'name': '蜜桃橘', 'mode': 'light', 'group': 'gradient', 'hue': 0, 'sat': 78,
     'accent': '#e42526', 'gradient': ('#feb692', '#ea5455')},
    {'id': 'ch-sprout', 'name': '嫩芽绿', 'mode': 'light', 'group': 'gradient', 'hue': 147, 'sat': 67,
     'accent': '#28c76f', 'gradient': ('#81fbb8', '#28c76f')},
    {'id': 'ch-grape', 'name': '葡萄紫', 'mode': 'light', 'group': 'gradient', 'hue': 245, 'sat': 82,
     'accent': '#3220e9', 'gradient': ('#ce9ffc', '#7367f0')},
    {'id': 'ch-mint', 'name': '薄荷青', 'mode': 'light', 'group': 'gradient', 'hue': 174, 'sat': 61,
     'accent': '#32ccbc', 'gradient': ('#90f7ec', '#32ccbc')},
    # ---- CoolHue 渐变（深色 5）----
    {'id': 'ch-galaxy', 'name': '星夜紫', 'mode': 'dark', 'group': 'gradient', 'hue': 263, 'sat': 47,
     'accent': '#f97794', 'gradient': ('#f97794', '#623aa2')},
    {'id': 'ch-aurora', 'name': '极光青', 'mode': 'dark', 'group': 'gradient', 'hue': 242, 'sat': 99,
     'accent': '#5efce8', 'gradient': ('#5efce8', '#736efe')},
    {'id': 'ch-gold', 'name': '鎏金蓝', 'mode': 'dark', 'group': 'gradient', 'hue': 234, 'sat': 80,
     'accent': '#ffdf1f', 'gradient': ('#ffdb01', '#0e197d')},
    {'id': 'ch-leaf', 'name': '翡翠绿', 'mode': 'dark', 'group': 'gradient', 'hue': 211, 'sat': 85,
     'accent': '#79f1a4', 'gradient': ('#79f1a4', '#0e5cad')},
    {'id': 'ch-berry', 'name': '莓果粉', 'mode': 'dark', 'group': 'gradient', 'hue': 287, 'sat': 73,
     'accent': '#f761a1', 'gradient': ('#f761a1', '#8c1bab')},
    # ---- 自动 ----
    {'id': 'system', 'name': '跟随系统', 'mode': 'auto', 'hue': 0, 'sat': 0, 'accent': DEFAULT_ACCENT, 'builtin': True},
]
PALETTE_BY_ID = {p['id']: p for p in PALETTES}

# 内置主题的真实配色（与 app.py 里 :root / html.dark-ui 的默认变量一致），用于卡片缩略图和启动画面
_BUILTIN_COLORS = {
    'light': {'paper': '#f7f6f3', 'page': '#ffffff', 'ink': '#37352f', 'ink_soft': 'rgba(55, 53, 47, 0.45)',
              'hairline': '#e9e7e4', 'accent': DEFAULT_ACCENT},
    'dark': {'paper': '#191918', 'page': '#202020', 'ink': '#e8e5e0', 'ink_soft': 'rgba(232, 229, 224, 0.45)',
             'hairline': '#33322f', 'accent': DEFAULT_ACCENT},
}


def is_valid_hex(value):
    """是否为 '#rrggbb'。"""
    if not isinstance(value, str) or len(value) != 7 or value[0] != '#':
        return False
    return all(ch in '0123456789abcdefABCDEF' for ch in value[1:])


def hex_to_hls(hex_color):
    """'#rrggbb' -> (h 0~360, s 0~100, l 0~100)。"""
    r = int(hex_color[1:3], 16) / 255.0
    g = int(hex_color[3:5], 16) / 255.0
    b = int(hex_color[5:7], 16) / 255.0
    h, l, s = colorsys.rgb_to_hls(r, g, b)
    return h * 360.0, s * 100.0, l * 100.0


def hls_to_hex(h, s, l):
    """(h, s, l) -> '#rrggbb'。"""
    r, g, b = colorsys.hls_to_rgb((h % 360) / 360.0, min(max(l, 0.0), 100.0) / 100.0,
                                  min(max(s, 0.0), 100.0) / 100.0)
    return '#{:02x}{:02x}{:02x}'.format(round(r * 255), round(g * 255), round(b * 255))


def _hsl_css(h, s, l):
    return f'hsl({h:.0f}, {s:.1f}%, {l:.1f}%)'


def _rgb(hsl_tuple):
    h, s, l = hsl_tuple
    r, g, b = colorsys.hls_to_rgb((h % 360) / 360.0, l / 100.0, s / 100.0)
    return round(r * 255), round(g * 255), round(b * 255)


def custom_accent(color, mode):
    """自选颜色里真正用作强调色的值：太浅/太深会往可用区间收一点，免得看不清。"""
    if not is_valid_hex(color):
        color = DEFAULT_ACCENT
    h, s, l = hex_to_hls(color)
    s = max(s, 22.0)
    if mode == 'dark':
        l = min(max(l, 56.0), 78.0)
    else:
        l = min(max(l, 30.0), 52.0)
    return hls_to_hex(h, s, l)


def _tokens_from_hsl(h, s, mode, accent):
    """按色相/饱和度 + 明暗模式派生一整组 CSS 变量（变量名与 app.py 的样式表一致）。"""
    if mode == 'dark':
        tint = min(max(s * 0.35, 8.0), 22.0)
        spec = {
            '--paper': (h, tint, 8.5),
            '--page': (h, tint * 0.9, 12.0),
            '--hover': (h, tint * 0.9, 16.0),
            '--pressed': (h, tint * 0.9, 20.0),
            '--hairline': (h, tint * 0.9, 19.5),
            '--rule': (h, tint * 0.9, 18.0),
        }
        ink_s = min(s * 0.35, 14.0)
        ink = (h, ink_s, 89.0)
        ink_strong = (h, ink_s, 95.0)
    else:
        tint = min(s * 0.35, 22.0)
        spec = {
            '--paper': (h, tint * 0.9, 96.5),
            '--page': (h, tint * 0.5, 99.2),
            '--hover': (h, tint, 93.2),
            '--pressed': (h, tint, 88.5),
            '--hairline': (h, tint, 90.0),
            '--rule': (h, tint, 88.0),
        }
        ink_s = min(s * 0.4, 20.0)
        ink = (h, ink_s, 20.0)
        ink_strong = (h, ink_s, 12.0)
    tokens = {k: _hsl_css(*v) for k, v in spec.items()}
    tokens['--ink'] = _hsl_css(*ink)
    tokens['--ink-strong'] = _hsl_css(*ink_strong)
    r, g, b = _rgb(ink)
    tokens['--ink-70'] = f'rgba({r}, {g}, {b}, 0.72)'
    tokens['--ink-60'] = f'rgba({r}, {g}, {b}, 0.62)'
    tokens['--ink-45'] = f'rgba({r}, {g}, {b}, 0.45)'
    return tokens


def tokens_for(palette_id, custom_color=DEFAULT_ACCENT, custom_mode='light'):
    """需要写到 <html> 行内样式的 CSS 变量；内置主题（纸白/墨夜/跟随系统）返回 {}。"""
    if palette_id == CUSTOM_ID:
        color = custom_color if is_valid_hex(custom_color) else DEFAULT_ACCENT
        mode = 'dark' if custom_mode == 'dark' else 'light'
        h, s, _ = hex_to_hls(color)
        return _tokens_from_hsl(h, s, mode, custom_accent(color, mode))
    entry = PALETTE_BY_ID.get(palette_id or '')
    if not entry or entry.get('builtin'):
        return {}
    return _tokens_from_hsl(entry['hue'], entry['sat'], entry['mode'], entry['accent'])


def accent_for(palette_id, custom_color=DEFAULT_ACCENT, custom_mode='light'):
    """该调色盘对应的强调色（--accent）。"""
    if palette_id == CUSTOM_ID:
        return custom_accent(custom_color, 'dark' if custom_mode == 'dark' else 'light')
    entry = PALETTE_BY_ID.get(palette_id or '')
    return entry['accent'] if entry else DEFAULT_ACCENT


def preview_colors(palette_id, custom_color=DEFAULT_ACCENT, custom_mode='light'):
    """调色盘卡片缩略图需要的颜色：paper / page / ink / ink_soft / hairline / accent / mode。"""
    if palette_id == CUSTOM_ID:
        color = custom_color if is_valid_hex(custom_color) else DEFAULT_ACCENT
        mode = 'dark' if custom_mode == 'dark' else 'light'
        h, s, _ = hex_to_hls(color)
        acc = custom_accent(color, mode)
        t = _tokens_from_hsl(h, s, mode, acc)
        return {'paper': t['--paper'], 'page': t['--page'], 'ink': t['--ink'], 'ink_soft': t['--ink-45'],
                'hairline': t['--hairline'], 'accent': acc, 'mode': mode}
    entry = PALETTE_BY_ID.get(palette_id or '')
    if not entry or entry.get('builtin'):
        if entry and entry.get('mode') in ('light', 'dark'):
            base = dict(_BUILTIN_COLORS[entry['mode']])
            base['mode'] = entry['mode']
            return base
        # 跟随系统：缩略图用明暗各半
        base = dict(_BUILTIN_COLORS['light'])
        base['mode'] = 'auto'
        return base
    t = _tokens_from_hsl(entry['hue'], entry['sat'], entry['mode'], entry['accent'])
    return {'paper': t['--paper'], 'page': t['--page'], 'ink': t['--ink'], 'ink_soft': t['--ink-45'],
            'hairline': t['--hairline'], 'accent': entry['accent'], 'mode': entry['mode']}


def _paper_hex(h, s, mode):
    """底色（--paper）的十六进制形式：窗口创建时 background_color 只认 #rrggbb。"""
    tint = min(max(s * 0.35, 8.0), 22.0)
    if mode == 'dark':
        return hls_to_hex(h, tint, 8.5)
    return hls_to_hex(h, tint * 0.9, 96.5)


def splash_paper(palette_id, custom_color=DEFAULT_ACCENT, custom_mode='light', theme='dark'):
    """启动画面底色（十六进制）与强调色：跟随当前调色盘；theme 是 auto 解析后的 light/dark。"""
    pid = palette_id or ''
    if pid == CUSTOM_ID:
        color = custom_color if is_valid_hex(custom_color) else DEFAULT_ACCENT
        mode = 'dark' if custom_mode == 'dark' else 'light'
        h, s, _ = hex_to_hls(color)
        return _paper_hex(h, s, mode), custom_accent(color, mode)
    entry = PALETTE_BY_ID.get(pid)
    if entry and not entry.get('builtin'):
        return _paper_hex(entry['hue'], entry['sat'], entry['mode']), entry['accent']
    base = _BUILTIN_COLORS['dark' if theme == 'dark' else 'light']
    return base['paper'], base['accent']

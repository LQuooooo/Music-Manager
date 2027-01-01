"""新增功能页面：格式转换 / 音频编辑 / 视频转 AMV / 在线搜歌。

由 app.py 的 root() 调用，所有页面用 NiceGUI 构建，复用主程序的主题样式（surface / 深色模式）。
"""
import tkinter as tk  # noqa: E402  文件选择对话框（此前缺失，选择框功能会静默失败）
from tkinter import filedialog  # noqa: E402
import asyncio
import json
import os
import webbrowser

from nicegui import ui, run

import converter as C
import music_search as M
import netease_ui

VIDEO_PATTERNS = '*.mp4 *.mkv *.avi *.mov *.webm *.flv *.wmv *.m4v *.amv *.mpg *.mpeg *.ts *.3gp *.rm *.rmvb *.vob *.asf *.ogv'
AUDIO_PATTERNS = '*.mp3 *.wav *.flac *.m4a *.aac *.ogg *.opus *.wma *.ape *.aiff *.aif *.ac3'
AV_FILETYPES = [('音频 / 视频文件', AUDIO_PATTERNS + ' ' + VIDEO_PATTERNS), ('所有文件', '*.*')]
VIDEO_FILETYPES = [('视频文件', VIDEO_PATTERNS), ('所有文件', '*.*')]


# ================= 通用小工具 =================
def _pick_files(title, filetypes=AV_FILETYPES):
    try:
        root = tk.Tk()
        root.withdraw()
        root.attributes('-topmost', True)
        files = filedialog.askopenfilenames(title=title, filetypes=filetypes)
        root.destroy()
        return [os.path.normpath(f) for f in files]
    except Exception as ex:
        print(f'打开文件选择失败：{ex}')
        return []


def _pick_folder(initial, title):
    try:
        root = tk.Tk()
        root.withdraw()
        root.attributes('-topmost', True)
        folder = filedialog.askdirectory(title=title, initialdir=initial if os.path.isdir(initial) else None)
        root.destroy()
        return folder.replace('/', '\\') if folder else None
    except Exception as ex:
        print(f'打开目录选择失败：{ex}')
        return None


def _get_tool_dir(state):
    d = (state.get('tool_output_dir') or '').strip()
    if d:
        return d
    base = state.get('default_music_dir') or state.get('folder_path') or os.path.expanduser('~')
    return os.path.join(base, '转换输出')


def _get_dl_dir(state):
    d = (state.get('download_dir') or '').strip()
    return d or state.get('default_music_dir') or state.get('folder_path') or os.path.expanduser('~')


def _fmt_dur_ms(ms):
    try:
        return C.fmt_duration(float(ms) / 1000.0)
    except (TypeError, ValueError):
        return '--:--'


def _scan_item(label, title, summary):
    """统计 / 切换项：12px 大写标签 + 16px 标题 + 12px 摘要。"""
    with ui.column().classes('scan-item'):
        ui.label(label).classes('scan-label')
        ui.label(title).classes('scan-item-title')
        ui.label(summary).classes('scan-item-sub')


def _scan_row(items):
    """单独成行的横排（三到四项）。"""
    with ui.row().classes('scan-row shrink-0'):
        for label, title, summary in items:
            _scan_item(label, title, summary)


def _page_header(title, lead='', items=None, render=None, lead_html='', corner=None):
    """紧凑页头：左侧 22px 标题，右侧（items 或 render 回调）同一行横排；有右侧项时不再显示导语；
    corner 回调渲染到整行最右上角（用于页面级切换控件）；底部 1px 横线。"""
    merged = bool(items or render)
    with ui.column().classes('scan-header shrink-0'):
        with ui.row().classes('scan-head-row'):
            with ui.column().classes('scan-head-main' + ('' if merged else ' scan-head-solo')):
                ui.label(title).classes('scan-title')
                if not merged:
                    if lead_html:
                        ui.html(lead_html).classes('scan-lead')
                    elif lead:
                        ui.label(lead).classes('scan-lead')
            if merged:
                with ui.row().classes('scan-row scan-row-inline'):
                    if render:
                        render()
                    for label, t, summary in (items or []):
                        _scan_item(label, t, summary)
            if corner:
                with ui.row().classes('scan-head-corner shrink-0'):
                    corner()
        ui.element('div').classes('scan-rule')


def _scan_header(title, lead, lead_html=''):
    """兼容旧调用：仅标题 + 导语。"""
    _page_header(title, lead, lead_html=lead_html)


def _output_dir_block(get_dir, set_dir, title='输出目录'):
    """渲染输出目录选择块，返回目录标签元素。"""
    with ui.column().classes('w-full gap-1'):
        ui.label(title).classes('text-xs text-gray-500')
        lbl = ui.label(get_dir()).classes(
            'text-xs text-gray-700 break-all bg-gray-50 border border-gray-200 rounded-lg px-2 py-1 w-full')

        async def choose():
            d = await run.io_bound(_pick_folder, get_dir(), '选择输出目录')
            if d:
                set_dir(d)
                lbl.set_text(get_dir())

        with ui.row().classes('w-full gap-1'):
            ui.button('选择目录', icon='folder_open', on_click=choose).props('flat dense no-caps color=primary')
            ui.button('打开目录', icon='open_in_new', on_click=lambda: C.open_folder(get_dir())).props(
                'flat dense no-caps color=primary')
    return lbl


def _quality_controls():
    bitrate = ui.select(C.BITRATE_CHOICES, value='192k', label='码率（kbps）').props('outlined dense').classes('w-full')
    sample_rate = ui.select(C.SAMPLE_RATE_CHOICES, value='keep', label='采样率').props('outlined dense').classes('w-full')
    channels = ui.select(C.CHANNEL_CHOICES, value='keep', label='声道').props('outlined dense').classes('w-full')
    return bitrate, sample_rate, channels


def _append_result_row(results_col, ok, src, out, err):
    with results_col:
        with ui.row().classes(
                'w-full items-start gap-2 px-2 py-2 rounded border border-gray-200 no-wrap').style(
                'flex-wrap: nowrap'):
            ui.icon('check_circle' if ok else 'error').classes(
                'text-base shrink-0 ' + ('ic-ok' if ok else 'ic-err'))
            with ui.column().classes('flex-1 min-w-0 gap-0'):
                ui.label(os.path.basename(src)).classes('text-sm text-gray-700 break-all')
                if ok:
                    try:
                        sz = C.human_size(os.path.getsize(out))
                    except OSError:
                        sz = ''
                    ui.label(f'→ {os.path.basename(out)}   {sz}').classes('text-xs text-gray-500 break-all')
                else:
                    ui.label(err or '处理失败').classes('text-xs text-red-600 break-all')


async def _run_batch(ctx, files, out_dir, work, start_btn, progress, status_label, results_col, verb='转换'):
    try:
        os.makedirs(out_dir, exist_ok=True)
    except Exception as ex:
        ui.notify(f'无法创建输出目录：{ex}', type='negative')
        return
    start_btn.disable()
    progress.set_value(0)
    results_col.clear()
    ok = fail = 0
    status_label.set_text('准备中…')
    try:
        for i, src in enumerate(files):
            status_label.set_text(f'正在{verb} {i + 1}/{len(files)}：{os.path.basename(src)}')
            try:
                out = await run.io_bound(work, src)
                ok += 1
                _append_result_row(results_col, True, src, out, '')
            except Exception as ex:
                fail += 1
                _append_result_row(results_col, False, src, '', str(ex))
            progress.set_value((i + 1) / len(files))
            await asyncio.sleep(0.02)
    finally:
        start_btn.enable()
    msg = f'{verb}完成：成功 {ok} 个' + (f'，失败 {fail} 个' if fail else '')
    status_label.set_text(('' if not fail else '') + msg)
    ui.notify(msg, type='positive' if not fail else 'warning')
    if ok:
        try:
            ctx['on_files_added'](out_dir)
        except Exception:
            pass


class FileQueue:
    """待处理文件队列（卡片 + 文件列表），自动挂到当前容器。"""

    def __init__(self, allowed_exts, filetypes, empty_hint, title='待处理文件'):
        self.allowed = {e.lower() for e in allowed_exts}
        self.filetypes = filetypes
        self.empty_hint = empty_hint
        self.files = []
        with ui.card().classes('flex-1 min-w-[320px] p-4 surface flex flex-col gap-2'):
            with ui.row().classes('w-full items-center gap-2'):
                ui.label(title).classes('panel-title')
                self.count_label = ui.label('0 个').classes('text-xs text-gray-400')
                ui.space()
                ui.button('清空', on_click=self.clear).props('flat dense no-caps color=grey-7 size=sm')
            with ui.row().classes('w-full gap-2'):
                ui.button('添加文件', icon='add', on_click=self.add_dialog).props(
                    'unelevated color=primary no-caps dense')
                ui.button('添加文件夹', icon='folder_open', on_click=self.add_folder_dialog).props(
                    'outline color=primary no-caps dense')
            self.scroll = ui.scroll_area().classes(
                'w-full border border-gray-200 rounded').style('height: 170px')
            with self.scroll:
                self.list_col = ui.column().classes('w-full gap-0 p-1')
            self.render()

    def snapshot(self):
        return list(self.files)

    def add_paths(self, paths):
        existing = {os.path.normcase(os.path.abspath(p)) for p in self.files}
        added = dup = skipped = 0
        for p in paths:
            if not os.path.isfile(p):
                continue
            if self.allowed and os.path.splitext(p)[1].lower() not in self.allowed:
                skipped += 1
                continue
            key = os.path.normcase(os.path.abspath(p))
            if key in existing:
                dup += 1
                continue
            existing.add(key)
            self.files.append(p)
            added += 1
        self.render()
        if added:
            msg = f'已添加 {added} 个文件'
            if skipped:
                msg += f'（忽略 {skipped} 个不支持的文件）'
            ui.notify(msg, type='positive')
        elif skipped:
            ui.notify(f'这些文件类型不支持（支持：{" / ".join(sorted(x.lstrip(".") for x in self.allowed))}）', type='warning')
        elif dup:
            ui.notify('文件已在列表中', type='info')

    async def add_dialog(self):
        self.add_paths(await run.io_bound(_pick_files, '选择要处理的文件', self.filetypes))

    async def add_folder_dialog(self):
        folder = await run.io_bound(_pick_folder, os.path.expanduser('~'), '选择文件夹（会添加其中所有支持的文件）')
        if not folder:
            return
        def scan():
            found = []
            for root, _, names in os.walk(folder):
                for n in sorted(names):
                    if os.path.splitext(n)[1].lower() in self.allowed:
                        found.append(os.path.join(root, n))
            return found
        found = await run.io_bound(scan)
        if not found:
            ui.notify('该文件夹里没有支持的文件', type='warning')
            return
        self.add_paths(found)

    def remove(self, path):
        for i, p in enumerate(self.files):
            if p == path:
                del self.files[i]
                break
        self.render()

    def clear(self):
        if self.files:
            self.files.clear()
            self.render()

    def render(self):
        self.list_col.clear()
        self.count_label.set_text(f'{len(self.files)} 个')
        with self.list_col:
            if not self.files:
                ui.label(self.empty_hint).classes('text-xs text-gray-400 p-2')
                return
            for p in self.files:
                ext = os.path.splitext(p)[1].lower()
                try:
                    size = C.human_size(os.path.getsize(p))
                except OSError:
                    size = ''
                with ui.row().classes('queue-row w-full items-center gap-2 no-wrap').style(
                        'flex-wrap: nowrap'):
                    ui.icon('movie' if ext in C.VIDEO_EXTS else 'audiotrack').classes('text-base text-gray-400 shrink-0')
                    with ui.column().classes('flex-1 min-w-0 gap-0'):
                        ui.label(os.path.basename(p)).classes('text-sm text-gray-700 truncate')
                        ui.label(f'{ext.lstrip(".").upper() or "文件"} · {size}').classes('text-xs text-gray-400')
                    ui.button(icon='close', on_click=lambda _, pp=p: self.remove(pp)).props(
                        'flat dense round size=sm color=grey-7').tooltip('移除')


# ================= 1. 音频格式转换 =================
def build_format_page(ctx):
    state = ctx['state']

    def get_dir():
        return _get_tool_dir(state)

    def set_dir(d):
        state['tool_output_dir'] = d
        ctx['save_layout']()

    with ui.column().classes('w-full h-full gap-3 overflow-y-auto pr-1'):
        _page_header('音频格式转换',
                     '批量把音频或视频转换为 MP3 / WAV / FLAC / M4A / AAC / OGG / Opus；可设置码率、采样率、声道。'
                     '视频文件会自动提取音轨（MP4 转 MP3 等）。')
        with ui.row().classes('w-full gap-3 items-stretch no-wrap').style('flex-wrap: nowrap; align-items: flex-start'):
            queue = FileQueue(C.AUDIO_EXTS | C.VIDEO_EXTS, AV_FILETYPES,
                              '还没有文件。点击「添加文件」或「添加文件夹」开始。')
            with ui.card().classes('w-[380px] shrink-0 p-4 surface rounded-2xl shadow-lg flex flex-col gap-2'):
                ui.label('输出设置').classes('text-base font-bold text-gray-800')
                fmt_sel = ui.select({k: f"{v['label']} · {v['desc']}" for k, v in C.AUDIO_FORMATS.items()},
                                    value='mp3', label='目标格式').props('outlined dense').classes('w-full')
                fmt_hint = ui.label('MP3：日常播放与分享 · 兼容性最好').classes('text-xs text-gray-500')
                bitrate, sample_rate, channels = _quality_controls()
                ui.label('WAV / FLAC 为无损格式，码率设置不生效；保持「采样率/声道」会沿用原文件参数。').classes(
                    'text-xs text-gray-400 leading-relaxed')
                ui.separator().classes('my-1')
                _output_dir_block(get_dir, set_dir, '输出目录（转换后的文件保存到这里）')
                start_btn = ui.button('开始转换').classes('w-full rounded-lg mt-1').props(
                    'unelevated color=primary no-caps size=md')
                progress = ui.linear_progress(value=0, show_value=False).classes('w-full')
                status = ui.label('选择文件后点击「开始转换」').classes('text-xs text-gray-500 break-words')

                def on_fmt(e):
                    meta = C.AUDIO_FORMATS.get(e.value, {})
                    fmt_hint.set_text(f"{meta.get('label', '')}：{meta.get('desc', '')}")

                fmt_sel.on_value_change(on_fmt)

                async def on_start():
                    files = queue.snapshot()
                    if not files:
                        ui.notify('请先添加要转换的文件', type='warning')
                        return
                    fmt = fmt_sel.value
                    out_dir = get_dir()
                    br, sr, ch = bitrate.value, sample_rate.value, channels.value
                    work = lambda src: C.convert_audio(src, fmt, out_dir, bitrate=br, sample_rate=sr, channels=ch)
                    await _run_batch(ctx, files, out_dir, work, start_btn, progress, status, results_col, verb='转换')

                start_btn.on('click', on_start)

        with ui.card().classes('w-full p-4 surface rounded-2xl shadow-lg flex flex-col gap-2'):
            with ui.row().classes('w-full items-center gap-2'):
                ui.label('处理结果').classes('text-base font-bold text-gray-800')
                ui.space()
                ui.button('打开输出目录', icon='folder_open', on_click=lambda: C.open_folder(get_dir())).props(
                    'flat dense no-caps color=primary')
            results_col = ui.column().classes('w-full gap-1.5')
            with results_col:
                ui.label('转换结果会显示在这里').classes('text-xs text-gray-400')


# ================= 2. 音频编辑（静音/裁剪/变速/音量） =================
def build_edit_page(ctx):
    state = ctx['state']

    def get_dir():
        return _get_tool_dir(state)

    def set_dir(d):
        state['tool_output_dir'] = d
        ctx['save_layout']()

    with ui.column().classes('w-full h-full gap-3 overflow-y-auto pr-1'):
        _page_header('音频编辑',
                     '静音切除、音频裁剪、变速、音量调整，全部批量处理；处理结果可另存为 MP3 / WAV / FLAC / M4A / AAC / OGG / Opus。')
        with ui.row().classes('w-full gap-3 items-stretch no-wrap').style('flex-wrap: nowrap; align-items: flex-start'):
            queue = FileQueue(C.AUDIO_EXTS | C.VIDEO_EXTS, AV_FILETYPES,
                              '还没有文件。添加音频（或带音轨的视频）后选择编辑功能。')
            with ui.card().classes('w-[380px] shrink-0 p-4 surface rounded-2xl shadow-lg flex flex-col gap-2'):
                ui.label('编辑设置').classes('text-base font-bold text-gray-800')
                mode_panels = {}

                def switch_mode(e):
                    val = e.value
                    for k, p in mode_panels.items():
                        p.set_visibility(k == val)

                mode_sel = ui.select({
                    'silence': '静音切除',
                    'crop': '音频裁剪',
                    'speed': '音频变速',
                    'volume': '音量调整',
                }, value='silence', label='编辑功能', on_change=switch_mode).props('outlined dense').classes('w-full')

                # ---- 静音切除 ----
                with ui.column().classes('w-full gap-2') as p_silence:
                    threshold = ui.select({
                        '-50': '-50 dB（最灵敏）', '-45': '-45 dB', '-40': '-40 dB（推荐）',
                        '-35': '-35 dB', '-30': '-30 dB（只剪明显静音）',
                    }, value='-40', label='判定阈值（低于它的算静音）').props('outlined dense').classes('w-full')
                    with ui.row().classes('w-full gap-2 no-wrap'):
                        min_silence = ui.select({
                            '0.2': '0.2 秒', '0.3': '0.3 秒', '0.5': '0.5 秒（推荐）', '1': '1 秒',
                        }, value='0.5', label='最短静音').props('outlined dense').classes('flex-1')
                        margin = ui.select({
                            '0': '0 秒', '0.05': '0.05 秒', '0.1': '0.1 秒（推荐）', '0.2': '0.2 秒',
                        }, value='0.1', label='保留边距').props('outlined dense').classes('flex-1')
                    keep_edges = ui.checkbox('保留首尾静音', value=False).props('dense color=primary')
                    ui.label('只有超过「最短静音」的停顿才会被剪掉；剪口两侧保留「边距」秒缓冲。'
                             '不勾选「保留首尾静音」时，开头和结尾的静音也会被剪掉。').classes(
                        'text-xs text-gray-400 leading-relaxed')
                mode_panels['silence'] = p_silence

                # ---- 音频裁剪 ----
                with ui.column().classes('w-full gap-2') as p_crop:
                    crop_mode = ui.select({'seconds': '按秒（开始 / 结束时间）', 'percent': '按百分比（0~100%）'},
                                          value='seconds', label='裁剪方式').props('outlined dense').classes('w-full')
                    with ui.row().classes('w-full gap-2 no-wrap') as crop_sec_row:
                        crop_start = ui.number('开始时间', value=0, min=0, step=1, precision=2, suffix='秒').props(
                            'outlined dense').classes('flex-1')
                        crop_end = ui.number('结束时间', value=0, min=0, step=1, precision=2, suffix='秒').props(
                            'outlined dense').classes('flex-1')
                    with ui.row().classes('w-full gap-2 no-wrap') as crop_pct_row:
                        pct_start = ui.number('开始', value=0, min=0, max=100, step=1, precision=1, suffix='%').props(
                            'outlined dense').classes('flex-1')
                        pct_end = ui.number('结束', value=100, min=0, max=100, step=1, precision=1, suffix='%').props(
                            'outlined dense').classes('flex-1')
                    crop_pct_row.set_visibility(False)
                    ui.label('「按秒」时结束时间填 0 表示截到结尾；「按百分比」时 0~100 表示从 0% 截到 100%。').classes(
                        'text-xs text-gray-400 leading-relaxed')

                    def on_crop_mode(e):
                        crop_sec_row.set_visibility(e.value == 'seconds')
                        crop_pct_row.set_visibility(e.value == 'percent')

                    crop_mode.on_value_change(on_crop_mode)
                mode_panels['crop'] = p_crop

                # ---- 音频变速 ----
                with ui.column().classes('w-full gap-2') as p_speed:
                    speed_sel = ui.select({
                        '0.5': '0.5×（慢放一半）', '0.75': '0.75×', '1': '1×（原速）',
                        '1.25': '1.25×', '1.5': '1.5×', '2': '2×（快放一倍）', 'custom': '自定义…',
                    }, value='1.25', label='倍速').props('outlined dense').classes('w-full')
                    with ui.row().classes('w-full items-center gap-2 no-wrap') as custom_row:
                        custom_speed = ui.number('自定义倍速', value=1.25, min=0.25, max=4, step=0.05, precision=2,
                                                 suffix='×').props('outlined dense').classes('flex-1')
                    custom_row.set_visibility(False)
                    keep_pitch = ui.checkbox('保持原音高', value=True).props('dense color=primary')
                    ui.label('保持原音高时只改变速度（atempo）；取消勾选后音调也会跟着变高/变低（类似磁带快放）。').classes(
                        'text-xs text-gray-400 leading-relaxed')

                    def on_speed_sel(e):
                        custom_row.set_visibility(e.value == 'custom')

                    speed_sel.on_value_change(on_speed_sel)
                mode_panels['speed'] = p_speed

                # ---- 音量调整 ----
                with ui.column().classes('w-full gap-2') as p_volume:
                    gain = ui.number('增益', value=0, min=-30, max=30, step=1, precision=1, suffix='dB').props(
                        'outlined dense').classes('w-full')
                    normalize = ui.checkbox('峰值归一化至 -1 dBFS', value=False).props('dense color=primary')
                    with ui.row().classes('w-full gap-2 no-wrap'):
                        fade_in = ui.number('淡入', value=0, min=0, step=0.1, precision=1, suffix='秒').props(
                            'outlined dense').classes('flex-1')
                        fade_out = ui.number('淡出', value=0, min=0, step=0.1, precision=1, suffix='秒').props(
                            'outlined dense').classes('flex-1')
                    limiter = ui.checkbox('软限幅（防止爆音）', value=False).props('dense color=primary')
                    ui.label('增益整体调大或调小音量；勾选归一化后会把最大峰值统一到 -1 dBFS（避免忽大忽小和削波）。'
                             '淡入/淡出填 0 表示不处理。').classes('text-xs text-gray-400 leading-relaxed')
                mode_panels['volume'] = p_volume
                p_crop.set_visibility(False)
                p_speed.set_visibility(False)
                p_volume.set_visibility(False)

                ui.separator().classes('my-1')
                ui.label('输出格式').classes('text-xs text-gray-500')
                fmt_sel = ui.select({k: f"{v['label']} · {v['desc']}" for k, v in C.AUDIO_FORMATS.items()},
                                    value='mp3', label='目标格式').props('outlined dense').classes('w-full')
                bitrate, sample_rate, channels = _quality_controls()
                _output_dir_block(get_dir, set_dir, '输出目录')
                start_btn = ui.button('开始处理').classes('w-full rounded-lg mt-1').props(
                    'unelevated color=primary no-caps size=md')
                progress = ui.linear_progress(value=0, show_value=False).classes('w-full')
                status = ui.label('选择编辑功能和文件后点击「开始处理」').classes('text-xs text-gray-500 break-words')

                async def on_start():
                    files = queue.snapshot()
                    if not files:
                        ui.notify('请先添加要处理的音频文件', type='warning')
                        return
                    out_dir = get_dir()
                    fmt = fmt_sel.value
                    br, sr, ch = bitrate.value, sample_rate.value, channels.value
                    mode = mode_sel.value

                    def fnum(widget, default=0.0):
                        try:
                            v = widget.value
                            return float(default if v is None or v == '' else v)
                        except (TypeError, ValueError):
                            return float(default)

                    if mode == 'silence':
                        thr = fnum(threshold, -40)
                        ms = fnum(min_silence, 0.5)
                        mg = fnum(margin, 0.1)
                        keep = bool(keep_edges.value)
                        work = lambda src: C.remove_silence(src, fmt, out_dir, bitrate=br, sample_rate=sr, channels=ch,
                                                            threshold_db=thr, min_silence=ms, margin=mg,
                                                            keep_edges=keep)
                        verb = '处理'
                    elif mode == 'crop':
                        cm = crop_mode.value
                        if cm == 'percent':
                            s_v, e_v = fnum(pct_start, 0), fnum(pct_end, 100)
                            if not (0 <= s_v < e_v <= 100):
                                ui.notify('百分比范围无效：开始需小于结束，且在 0~100 之间', type='warning')
                                return
                        else:
                            s_v, e_v = fnum(crop_start, 0), fnum(crop_end, 0)
                            if s_v < 0 or (e_v > 0 and e_v <= s_v):
                                ui.notify('时间范围无效：结束时间要大于开始时间（填 0 表示到结尾）', type='warning')
                                return
                        work = lambda src: C.crop_audio(src, fmt, out_dir, bitrate=br, sample_rate=sr, channels=ch,
                                                        mode=cm, start=s_v, end=e_v)
                        verb = '裁剪'
                    elif mode == 'speed':
                        sp = fnum(custom_speed, 1.25) if speed_sel.value == 'custom' else fnum(speed_sel, 1.0)
                        if not (0.25 <= sp <= 4.0):
                            ui.notify('倍速需要在 0.25× ~ 4× 之间', type='warning')
                            return
                        kp = bool(keep_pitch.value)
                        work = lambda src: C.change_speed(src, fmt, out_dir, bitrate=br, sample_rate=sr, channels=ch,
                                                          speed=sp, keep_pitch=kp)
                        verb = '处理'
                    else:
                        g = fnum(gain, 0)
                        fi, fo = fnum(fade_in, 0), fnum(fade_out, 0)
                        nm, lm = bool(normalize.value), bool(limiter.value)
                        work = lambda src: C.adjust_volume(src, fmt, out_dir, bitrate=br, sample_rate=sr, channels=ch,
                                                           gain_db=g, normalize=nm, fade_in=fi, fade_out=fo,
                                                           limiter=lm)
                        verb = '处理'
                    await _run_batch(ctx, files, out_dir, work, start_btn, progress, status, results_col, verb=verb)

                start_btn.on('click', on_start)

        with ui.card().classes('w-full p-4 surface rounded-2xl shadow-lg flex flex-col gap-2'):
            with ui.row().classes('w-full items-center gap-2'):
                ui.label('处理结果').classes('text-base font-bold text-gray-800')
                ui.space()
                ui.button('打开输出目录', icon='folder_open', on_click=lambda: C.open_folder(get_dir())).props(
                    'flat dense no-caps color=primary')
            results_col = ui.column().classes('w-full gap-1.5')
            with results_col:
                ui.label('处理结果会显示在这里').classes('text-xs text-gray-400')


# ================= 3. 视频转 AMV =================
def build_video_page(ctx):
    state = ctx['state']

    def get_dir():
        return _get_tool_dir(state)

    def set_dir(d):
        state['tool_output_dir'] = d
        ctx['save_layout']()

    with ui.column().classes('w-full h-full gap-3 overflow-y-auto pr-1'):
        _page_header('视频转 AMV',
                     '把 MP4 / MKV / AVI 等视频转换成适配 MP3 播放器的 AMV 标准格式；也可以在这里选择只把视频转成音频格式。')
        with ui.row().classes('w-full gap-3 items-stretch no-wrap').style('flex-wrap: nowrap; align-items: flex-start'):
            queue = FileQueue(C.VIDEO_EXTS, VIDEO_FILETYPES, '还没有视频。添加 MP4 / MKV / AVI 等视频文件。')
            with ui.card().classes('w-[380px] shrink-0 p-4 surface rounded-2xl shadow-lg flex flex-col gap-2'):
                ui.label('输出设置').classes('text-base font-bold text-gray-800')
                targets = {'amv': 'AMV（标准 · 适配 MP3 播放器）'}
                for k, v in C.AUDIO_FORMATS.items():
                    targets[k] = f"{v['label']} · 只提取音频"
                target_sel = ui.select(targets, value='amv', label='输出格式').props('outlined dense').classes('w-full')

                with ui.column().classes('w-full gap-1 p-3 rounded-xl bg-gray-50 border border-gray-200') as amv_box:
                    ui.label('标准 AMV 规格：160×112 · 10fps').classes('text-sm font-medium text-gray-800')
                    ui.label('AMV 视频 + ADPCM 22050Hz 单声道；已实测可在你的 MP3 上正常播放。'
                             '每分钟约 1.6~1.8 MB；没有音轨的视频会自动补静音。').classes(
                        'text-xs text-gray-500 leading-relaxed')
                with ui.column().classes('w-full gap-2') as audio_box:
                    bitrate, sample_rate, channels = _quality_controls()
                    ui.label('选择音频格式时只提取视频里的声音，不会保留画面。').classes('text-xs text-gray-400')
                audio_box.set_visibility(False)

                def on_target(e):
                    is_amv = e.value == 'amv'
                    amv_box.set_visibility(is_amv)
                    audio_box.set_visibility(not is_amv)

                target_sel.on_value_change(on_target)
                ui.separator().classes('my-1')
                _output_dir_block(get_dir, set_dir, '输出目录（AMV / 音频保存到这里）')
                start_btn = ui.button('开始转换').classes('w-full rounded-lg mt-1').props(
                    'unelevated color=primary no-caps size=md')
                progress = ui.linear_progress(value=0, show_value=False).classes('w-full')
                status = ui.label('添加视频后点击「开始转换」').classes('text-xs text-gray-500 break-words')

                async def on_start():
                    files = queue.snapshot()
                    if not files:
                        ui.notify('请先添加要转换的视频文件', type='warning')
                        return
                    out_dir = get_dir()
                    tgt = target_sel.value
                    if tgt == 'amv':
                        work = lambda src: C.convert_to_amv(src, out_dir)
                    else:
                        br, sr, ch = bitrate.value, sample_rate.value, channels.value
                        work = lambda src: C.convert_audio(src, tgt, out_dir, bitrate=br, sample_rate=sr, channels=ch)
                    await _run_batch(ctx, files, out_dir, work, start_btn, progress, status, results_col, verb='转换')

                start_btn.on('click', on_start)

        with ui.card().classes('w-full p-4 surface rounded-2xl shadow-lg flex flex-col gap-2'):
            with ui.row().classes('w-full items-center gap-2'):
                ui.label('处理结果').classes('text-base font-bold text-gray-800')
                ui.space()
                ui.button('打开输出目录', icon='folder_open', on_click=lambda: C.open_folder(get_dir())).props(
                    'flat dense no-caps color=primary')
            results_col = ui.column().classes('w-full gap-1.5')
            with results_col:
                ui.label('转换结果会显示在这里').classes('text-xs text-gray-400')


# ================= 4. 在线搜歌 / 试听 / 下载 =================
def _open_url(url):
    if not url:
        ui.notify('没有可打开的链接', type='warning')
        return
    try:
        webbrowser.open(url)
    except Exception as ex:
        ui.notify(f'打开浏览器失败：{ex}', type='negative')


def _copy_text(text):
    if not text:
        return
    try:
        ui.run_javascript(f'navigator.clipboard.writeText({json.dumps(text, ensure_ascii=False)});')
        ui.notify('已复制到剪贴板', type='positive')
    except Exception:
        pass


def build_search_page(ctx):
    state = ctx['state']

    def get_dl_dir():
        return _get_dl_dir(state)

    def set_dl_dir(d):
        state['download_dir'] = d
        ctx['save_layout']()

    def refresh_if_library(dest_dir):
        try:
            ctx['on_files_added'](dest_dir)
        except Exception:
            pass

    with ui.column().classes('w-full h-full gap-0 overflow-hidden'):
        src = {'value': 'netease'}

        def pick_source(key):
            src['value'] = key
            for k, sec in sections.items():
                sec.set_visibility(k == key)
            ui.run_javascript(
                "document.querySelectorAll('.scan-item[data-source]').forEach(el => "
                "el.classList.toggle('active', el.dataset.source === " + json.dumps(key) + "));")

        def _render_sources():
            for key, label, title, summary in (
                    ('netease', 'DOWNLOAD', '网易云音乐', '扫码登录后可下载 VIP / 无损曲目'),
                    ('ccmixter', 'DOWNLOAD', 'ccMixter', 'CC 授权音乐，可下载 MP3·FLAC'),
                    ('direct', 'DIRECT', '直链下载', '粘贴有权保存的直链，直接下载')):
                with ui.column().classes('scan-item clickable' + (' active' if key == 'netease' else '')).props(
                        f'data-source="{key}"').on('click', lambda _, k=key: pick_source(k)):
                    ui.label(label).classes('scan-label')
                    ui.label(title).classes('scan-item-title')
                    ui.label(summary).classes('scan-item-sub')

        _page_header('在线搜歌', render=_render_sources)

        with ui.row().classes('w-full items-center gap-1 justify-end shrink-0 py-1'):
            dl_lbl = ui.label('下载保存到：' + get_dl_dir()).classes('text-xs text-gray-500 truncate')
            async def choose_dl():
                d = await run.io_bound(_pick_folder, get_dl_dir(), '选择下载保存目录')
                if d:
                    set_dl_dir(d)
                    dl_lbl.set_text('下载保存到：' + get_dl_dir())
            ui.button('选择下载目录', icon='folder_open', on_click=choose_dl).props(
                'flat dense no-caps color=primary size=sm')
            ui.button('打开目录', icon='open_in_new', on_click=lambda: C.open_folder(get_dl_dir())).props(
                'flat dense no-caps color=primary size=sm')

        sections = {}

        # ---------- 4.1 网易云：扫码登录 / 搜索 / 链接解析 / 下载 ----------
        with ui.column().classes('w-full flex-1 min-h-0 gap-0 pt-2') as sec_ne:
            netease_ui.build_netease_section(ctx, sec_ne, get_dl_dir)
        sections['netease'] = sec_ne

        # ---------- 4.2 ccMixter 免费下载 ----------
        with ui.column().classes('w-full flex-1 min-h-0 gap-2 pt-2') as sec_cc:
            with ui.row().classes('w-full items-center gap-2 no-wrap'):
                cc_query = ui.input(placeholder='输入英文关键词，例如：piano / love / jazz（ccMixter 曲库以英文为主）').props(
                    'outlined dense clearable').classes('flex-1')
                cc_prefer = ui.select({'mp3': '优先 MP3', 'flac': '优先 FLAC', 'ogg': '优先 OGG'},
                                      value='mp3', label='下载格式').props('outlined dense').classes('w-32 shrink-0')
                cc_btn = ui.button('搜索', icon='search').props('unelevated color=primary no-caps dense')
            with ui.row().classes('w-full items-center gap-2 no-wrap callout'):
                ui.icon('headphones').classes('text-base')
                cc_playing = ui.label('点击结果里的「试听」播放片段').classes('text-sm text-gray-500 flex-1 truncate')
                ui.html('<audio id="cc-player" controls preload="none" style="width: 300px; height: 36px;"></audio>',
                        sanitize=False).classes('shrink-0')
            with ui.row().classes('w-full items-start gap-2 no-wrap callout'):
                ui.icon('info').classes('text-base')
                ui.label('ccMixter 的音乐采用 Creative Commons（CC）授权，可直接下载；使用时请遵守曲目各自的许可（署名等）。'
                         '勾选多个结果后点「下载所选」。').classes('text-sm text-gray-500 flex-1')
            cc_scroll = ui.scroll_area().classes('w-full flex-1 min-h-0 border border-gray-200 rounded')
            with cc_scroll:
                cc_col = ui.column().classes('w-full gap-0 p-1')
            cc_sel = {}
            with ui.row().classes('w-full items-center gap-3 no-wrap'):
                cc_dl_btn = ui.button('下载所选 (0)').props('unelevated color=primary no-caps')
                cc_status = ui.label('先搜索并勾选要下载的曲目').classes('text-xs text-gray-500 flex-1 truncate')

            def update_cc_btn():
                cc_dl_btn.set_text(f'下载所选 ({len(cc_sel)})')

            async def cc_download(items):
                if not items:
                    ui.notify('请先勾选要下载的曲目', type='warning')
                    return
                out_dir = get_dl_dir()
                try:
                    os.makedirs(out_dir, exist_ok=True)
                except Exception as ex:
                    ui.notify(f'无法创建下载目录：{ex}', type='negative')
                    return
                cc_dl_btn.disable()
                ok = fail = 0
                for i, item in enumerate(items):
                    cc_status.set_text(f'正在下载 {i + 1}/{len(items)}：{item.get("title", "")}')
                    try:
                        await run.io_bound(M.download_ccmixter_track, item, out_dir, cc_prefer.value)
                        ok += 1
                    except Exception as ex:
                        fail += 1
                        ui.notify(f"{item.get('title', '')} 下载失败：{ex}", type='negative')
                    await asyncio.sleep(0.02)
                cc_dl_btn.enable()
                msg = f'下载完成：成功 {ok} 首' + (f'，失败 {fail} 首' if fail else '')
                cc_status.set_text(('' if not fail else '') + msg + f' -> {out_dir}')
                ui.notify(msg, type='positive' if not fail else 'warning')
                if ok:
                    refresh_if_library(out_dir)

            async def cc_search():
                q = (cc_query.value or '').strip()
                if not q:
                    ui.notify('请输入要搜索的关键词', type='warning')
                    return
                cc_col.clear()
                cc_sel.clear()
                update_cc_btn()
                cc_status.set_text('正在搜索 ccMixter…')
                with cc_col:
                    ui.label('正在搜索 ccMixter…').classes('text-sm text-gray-500 p-3')
                try:
                    items = await run.io_bound(M.search_ccmixter, q, 10)
                except Exception as ex:
                    cc_col.clear()
                    cc_status.set_text(f'搜索失败：{ex}')
                    with cc_col:
                        ui.label(f'搜索失败：{ex}').classes('text-sm text-red-600 p-3')
                    return
                cc_col.clear()
                with cc_col:
                    if not items:
                        cc_status.set_text('没有找到结果，换个英文关键词试试')
                        ui.label('没有找到音乐，换个英文关键词试试。').classes('text-sm text-gray-500 p-3')
                        return
                    cc_status.set_text(f'找到 {len(items)} 首，勾选要下载的曲目后点「下载所选」')
                    for idx, item in enumerate(items):
                        fmts = item.get('formats') or {}
                        fmt_txt = ' / '.join(k.upper() for k in fmts.keys())
                        with ui.row().classes('result-row w-full no-wrap'):
                            def on_check(e, i=idx, it=item):
                                if e.value:
                                    cc_sel[i] = it
                                else:
                                    cc_sel.pop(i, None)
                                update_cc_btn()
                                cc_status.set_text(
                                    f'已选 {len(cc_sel)} 首，点击「下载所选」开始下载' if cc_sel
                                    else '先搜索并勾选要下载的曲目')
                            ui.checkbox(value=False, on_change=on_check).props('dense color=primary').classes('shrink-0')
                            with ui.column().classes('flex-1 min-w-0 gap-0'):
                                ui.label(item.get('title') or '').classes('text-base font-semibold text-gray-800 truncate')
                                sub = ' · '.join(x for x in (item.get('artist'), item.get('license'), fmt_txt) if x)
                                ui.label(sub).classes('text-sm text-gray-500 truncate')
                            ui.label(C.fmt_duration(item.get('duration') or 0)).classes('text-xs text-gray-400 shrink-0')
                            ui.button('试听', on_click=lambda _, it=item: cc_preview(it)).props(
                                'flat dense no-caps color=primary size=sm')
                            ui.button('下载', on_click=lambda _, it=item: cc_download([it])).props(
                                'flat dense no-caps color=primary size=sm')

            def cc_preview(item):
                ext, url = M.pick_cc_file(item, cc_prefer.value)
                if not url:
                    ui.notify('该曲目没有可用的音频文件', type='warning')
                    return
                ui.run_javascript(f"""
                    const a = document.getElementById('cc-player');
                    if (a) {{ a.src = {json.dumps(url)}; a.play().catch(e => console.warn(e)); }}
                """)
                cc_playing.set_text(f"正在试听：{item.get('title', '')} - {item.get('artist', '')}")

            cc_btn.on('click', cc_search)
            cc_query.on('keydown.enter', lambda: cc_search())
            cc_dl_btn.on('click', lambda: cc_download(list(cc_sel.values())))
            update_cc_btn()
        sections['ccmixter'] = sec_cc

        # ---------- 4.3 直链下载 ----------
        with ui.column().classes('w-full flex-1 min-h-0 gap-3 pt-2') as sec_direct:
            with ui.card().classes('w-full p-5 surface flex flex-col gap-3'):
                ui.label('音频直链下载').classes('panel-title')
                ui.label('把你有权保存的音频地址粘贴到这里（例如自己的文件、公共领域或开放授权音频）。'
                         '不支持需要登录、付费或受版权保护平台的无授权下载。').classes('text-sm text-gray-500 leading-relaxed')
                direct_url = ui.input(placeholder='音频文件地址（http/https 直链），例如 https://example.com/song.mp3').props(
                    'outlined dense').classes('w-full')
                direct_name = ui.input(placeholder='保存文件名（可留空，自动从链接识别），例如：我的录音.mp3').props(
                    'outlined dense').classes('w-full')
                with ui.row().classes('w-full items-center gap-3'):
                    direct_btn = ui.button('开始下载', icon='download').props('unelevated color=primary no-caps')
                    direct_status = ui.label('').classes('text-xs text-gray-500 flex-1 break-all')

                async def direct_download():
                    url = (direct_url.value or '').strip()
                    if not url:
                        ui.notify('请先填写音频文件地址', type='warning')
                        return
                    name = (direct_name.value or '').strip() or None
                    out_dir = get_dl_dir()
                    direct_btn.disable()
                    direct_status.set_text('正在下载…')
                    try:
                        path = await run.io_bound(M.download_file, url, out_dir, name, None)
                        direct_status.set_text(f'已保存：{path}（{C.human_size(os.path.getsize(path))}）')
                        ui.notify('下载完成', type='positive')
                        refresh_if_library(out_dir)
                    except Exception as ex:
                        direct_status.set_text(f'{ex}')
                        ui.notify(f'下载失败：{ex}', type='negative')
                    finally:
                        direct_btn.enable()

                direct_btn.on('click', direct_download)
        sections['direct'] = sec_direct

        for key, sec in sections.items():
            sec.set_visibility(key == 'netease')

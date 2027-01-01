"""音频工具箱页面：5 大音频工具（格式转换含视频提取音轨与 AMV 输出），支持「批量处理」与「可视化编辑」双模式。

界面基于 NiceGUI + 原生 Canvas，音频处理全部交给 converter.py（ffmpeg）。
开发期仍为外置 .py，可直接热更新；发布时与其余模块一起用 Cython 编译。
"""
import asyncio
import json
import os
import shutil
import tempfile
import time
import zipfile

from nicegui import app as nicegui_app, ui, run, context

import converter as C
import extra_pages as E

TOOLS = [
    ('silence', 'volume_off', '静音切除'),
    ('crop', 'content_cut', '音频裁剪'),
    ('speed', 'speed', '音频变速'),
    ('volume', 'tune', '音量调整'),
    ('format', 'sync_alt', '格式转换'),
]

PREVIEW_DIR = os.path.join(tempfile.gettempdir(), 'mp3manager_toolbox_preview')
WORK_DIR = os.path.join(tempfile.gettempdir(), 'mp3manager_toolbox_work')
os.makedirs(PREVIEW_DIR, exist_ok=True)
os.makedirs(WORK_DIR, exist_ok=True)
nicegui_app.add_static_files('/_tb_preview', PREVIEW_DIR)

_CSS = ""

_JS = """
<script>
window.tbWave = (function () {
  let peaks = [], dur = 0, cuts = [], sel = [0, 0], dragging = null, anchor = 0, lastEmit = 0;
  function canvas() { return document.getElementById('tb-wave-canvas'); }
  function xOf(t) { return dur > 0 ? (t / dur) * canvas().clientWidth : 0; }
  function tOf(ev) {
    const c = canvas(), r = c.getBoundingClientRect();
    return Math.max(0, Math.min(dur, ((ev.clientX - r.left) / Math.max(1, r.width)) * dur));
  }
  function emitSel() {
    const inp = document.querySelector('.tb-sel-input input');
    if (!inp) return;
    inp.value = JSON.stringify({start: +sel[0].toFixed(3), end: +sel[1].toFixed(3)});
    inp.dispatchEvent(new Event('input', {bubbles: true}));
  }
  function draw() {
    const c = canvas(); if (!c) return;
    const W = Math.max(100, c.clientWidth), H = Math.max(100, c.clientHeight);
    const dpr = window.devicePixelRatio || 1;
    if (c.width !== Math.floor(W * dpr) || c.height !== Math.floor(H * dpr)) {
      c.width = Math.floor(W * dpr); c.height = Math.floor(H * dpr);
    }
    const ctx = c.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, W, H);
    const cs = getComputedStyle(document.documentElement);
    const tok = (n, fb) => (cs.getPropertyValue(n) || fb).trim() || fb;
    const ink = tok('--ink', '#37352f');
    const accent = tok('--accent', '#e63946');
    const danger = tok('--marker-red', '#eb5757');
    ctx.strokeStyle = ink; ctx.globalAlpha = 0.16; ctx.lineWidth = 1;
    ctx.beginPath(); ctx.moveTo(0, H / 2); ctx.lineTo(W, H / 2); ctx.stroke();
    ctx.globalAlpha = 1;
    for (const rg of cuts) {
      const x1 = xOf(rg[0]), x2 = xOf(rg[1]);
      ctx.fillStyle = danger; ctx.globalAlpha = 0.12; ctx.fillRect(x1, 0, Math.max(1, x2 - x1), H);
      ctx.globalAlpha = 0.85; ctx.fillRect(x1, H - 3, Math.max(1, x2 - x1), 3);
      ctx.globalAlpha = 1;
    }
    if (peaks.length) {
      const bw = W / peaks.length;
      ctx.fillStyle = ink; ctx.globalAlpha = 0.55;
      for (let i = 0; i < peaks.length; i++) {
        const hi = peaks[i][1] / 100, lo = peaks[i][0] / 100;
        const y1 = H / 2 - hi * (H / 2 - 8), y2 = H / 2 - lo * (H / 2 - 8);
        ctx.fillRect(i * bw, Math.min(y1, y2), Math.max(1, bw * 0.72), Math.max(1, Math.abs(y2 - y1)));
      }
      ctx.globalAlpha = 1;
    }
    if (sel[1] > sel[0] + 0.001) {
      const x1 = xOf(sel[0]), x2 = xOf(sel[1]);
      ctx.fillStyle = accent; ctx.globalAlpha = 0.08; ctx.fillRect(x1, 0, x2 - x1, H);
      ctx.globalAlpha = 1;
      ctx.strokeStyle = accent; ctx.lineWidth = 1.5;
      ctx.beginPath(); ctx.moveTo(x1, 0); ctx.lineTo(x1, H); ctx.moveTo(x2, 0); ctx.lineTo(x2, H); ctx.stroke();
      ctx.fillStyle = accent;
      ctx.fillRect(x1 - 4, 0, 8, 10); ctx.fillRect(x1 - 4, H - 10, 8, 10);
      ctx.fillRect(x2 - 4, 0, 8, 10); ctx.fillRect(x2 - 4, H - 10, 8, 10);
    }
  }
  function bind() {
    const c = canvas(); if (!c || c.dataset.bound) return;
    c.dataset.bound = '1';
    c.addEventListener('pointerdown', function (e) {
      const t = tOf(e), x = e.clientX - c.getBoundingClientRect().left;
      const ds = Math.abs(x - xOf(sel[0])), de = Math.abs(x - xOf(sel[1]));
      if (ds < 14 && ds <= de) dragging = 'start';
      else if (de < 14) dragging = 'end';
      else { dragging = 'new'; anchor = t; sel = [t, t]; }
      try { c.setPointerCapture(e.pointerId); } catch (_) {}
      draw(); emitSel();
    });
    c.addEventListener('pointermove', function (e) {
      if (!dragging) return;
      const t = tOf(e);
      if (dragging === 'start') sel[0] = Math.max(0, Math.min(t, sel[1] - 0.05));
      else if (dragging === 'end') sel[1] = Math.min(dur, Math.max(t, sel[0] + 0.05));
      else sel = [Math.min(anchor, t), Math.max(anchor, t)];
      draw();
      const now = Date.now();
      if (now - lastEmit > 120) { lastEmit = now; emitSel(); }
    });
    const stop = function (e) {
      if (!dragging) return;
      dragging = null; draw(); emitSel();
      try { c.releasePointerCapture(e.pointerId); } catch (_) {}
    };
    c.addEventListener('pointerup', stop);
    c.addEventListener('pointercancel', stop);
    let resizeTimer = null;
    window.addEventListener('resize', function () {
      if (resizeTimer) clearTimeout(resizeTimer);
      resizeTimer = setTimeout(draw, 120);
    });
  }
  return {
    load: function (data) {
      peaks = data.peaks || []; dur = data.duration || 0; cuts = data.cuts || [];
      sel = data.selection || [0, dur]; dragging = null;
      bind(); draw();
    },
    setCuts: function (newCuts) { cuts = newCuts || []; draw(); },
    setSelection: function (s, e) { sel = [Math.max(0, s), Math.min(dur, e)]; draw(); },
    draw: draw
  };
})();
</script>
"""
ui.add_head_html(_CSS, shared=True)
ui.add_head_html(_JS, shared=True)


def _fmt_num(default, val, lo=None, hi=None):
    try:
        v = float(val)
    except (TypeError, ValueError):
        v = float(default)
    if lo is not None:
        v = max(lo, v)
    if hi is not None:
        v = min(hi, v)
    return v


def _toolbar_select(prefix, options, value, label, classes='w-full'):
    return ui.select(options, value=value, label=label).props('outlined dense').classes(classes)


def build_toolbox_page(ctx):
    state = ctx['state']
    _page_client = context.client

    def _notify(msg, type='info'):
        _page_client.run_javascript(
            'Quasar.Notify.create(' + json.dumps({'message': msg, 'type': type}) + ');')

    def get_dir():
        return E._get_tool_dir(state)

    def set_dir(d):
        state['tool_output_dir'] = d
        ctx['save_layout']()

    def refresh_library(out_dir):
        try:
            ctx['on_files_added'](out_dir)
        except Exception:
            pass

    with ui.column().classes('w-full h-full gap-2 overflow-y-auto tb-page pr-1'):
        # ---------- 页头：主标题右侧是 5 个工具标签，最右上角是模式切换 ----------
        tb = {'tool': 'format', 'mode': 'batch'}
        mode_sel = None

        def _header_tools():
            for key, icon, label in TOOLS:
                with ui.element('div').classes('tb-tool tb-tool-head' + (' active' if key == tb['tool'] else '')).props(
                        f'data-tool="{key}" role="button" tabindex="0"').on(
                        'click', lambda _, k=key: choose_tool(k)):
                    ui.icon(icon)
                    ui.label(label)

        def _header_corner():
            nonlocal mode_sel
            mode_sel = ui.toggle({'batch': '批量处理', 'visual': '可视化编辑'}, value='batch').props(
                'unelevated no-caps').classes('tb-mode-toggle')

        E._page_header('音频工具箱', render=_header_tools, corner=_header_corner)

        # ---------- 共享输出格式与编码参数 ----------
        fmt = {'value': 'mp3'}
        fmt_btns = {}
        with ui.card().classes('w-full px-3 py-2 surface flex flex-col gap-1 shrink-0'):
            with ui.row().classes('w-full items-center gap-2 no-wrap').style('flex-wrap: nowrap'):
                ui.label('输出格式').classes('text-xs text-gray-500 shrink-0')
                for k, meta in C.AUDIO_FORMATS.items():
                    def pick_fmt(k=k, m=meta):
                        fmt['value'] = k
                        for kk, btn in fmt_btns.items():
                            btn.props('unelevated color=primary' if kk == k else 'outline color=grey-7')
                        fmt_hint.set_text(f"{m['label']} · {m['desc']}")
                    fmt_btns[k] = ui.button(meta['label'], on_click=pick_fmt).props(
                        'unelevated color=primary' if k == 'mp3' else 'outline color=grey-7').classes(
                        'rounded-lg no-caps dense').tooltip(meta['desc'])

                def pick_amv():
                    fmt['value'] = 'amv'
                    for kk, btn in fmt_btns.items():
                        btn.props('unelevated color=primary' if kk == 'amv' else 'outline color=grey-7')
                    fmt_hint.set_text('AMV 视频 · 160×112 · 10fps · 适配 MP3/MP4 播放器')
                    if tb['tool'] != 'format':
                        choose_tool('format')
                    else:
                        apply_mode(mode_sel.value)
                fmt_btns['amv'] = ui.button('AMV', on_click=pick_amv).props(
                    'outline color=grey-7').classes('rounded-lg no-caps dense').tooltip(
                    'AMV 视频（适配 MP3/MP4 播放器）')
                ui.space()
                with ui.row().classes('gap-2 no-wrap items-center'):
                    bitrate = ui.select(C.BITRATE_CHOICES, value='192k', label='码率').props(
                        'outlined dense').classes('w-28')
                    sample_rate = ui.select(C.SAMPLE_RATE_CHOICES, value='keep', label='采样率').props(
                        'outlined dense').classes('w-44')
                    channels = ui.select(C.CHANNEL_CHOICES, value='keep', label='声道').props(
                        'outlined dense').classes('w-36')
            with ui.row().classes('w-full items-center gap-2 no-wrap'):
                fmt_hint = ui.label('MP3 · 日常播放与分享 · 兼容性最好').classes('text-xs text-gray-500 truncate flex-1')
                ui.label('输出目录：').classes('text-xs text-gray-500 shrink-0')
                dir_lbl = ui.label(get_dir()).classes('text-xs text-gray-400 truncate max-w-[380px]')
                ui.button('选择', icon='folder_open', on_click=lambda: _choose_dir()).props(
                    'flat dense no-caps color=primary size=sm')
                ui.button('打开', icon='open_in_new', on_click=lambda: C.open_folder(get_dir())).props(
                    'flat dense no-caps color=primary size=sm')

            async def _choose_dir():
                d = await run.io_bound(E._pick_folder, get_dir(), '选择输出目录')
                if d:
                    set_dir(d)
                    dir_lbl.set_text(get_dir())

        # ---------- 工具参数面板（共用） ----------
        panels = {}
        with ui.card().classes('w-full px-3 py-2 surface flex flex-col gap-2 shrink-0'):
            # 静音切除
            with ui.column().classes('w-full gap-2') as p_silence:
                with ui.row().classes('w-full gap-2 no-wrap items-center'):
                    thr_sel = _toolbar_select('thr', {'-50': '-50 dB（最灵敏）', '-45': '-45 dB', '-40': '-40 dB（推荐）',
                                                     '-35': '-35 dB', '-30': '-30 dB（只剪明显静音）'},
                                              '-40', '判定阈值', 'flex-1')
                    min_sel = _toolbar_select('min', {'0.2': '0.2 秒', '0.3': '0.3 秒', '0.5': '0.5 秒（推荐）', '1': '1 秒'},
                                              '0.5', '最短静音', 'w-44')
                    margin_sel = _toolbar_select('margin', {'0': '0 秒', '0.05': '0.05 秒', '0.1': '0.1 秒（推荐）', '0.2': '0.2 秒'},
                                                 '0.1', '保留边距', 'w-44')
                    keep_edges = ui.checkbox('保留首尾静音', value=False).props('dense color=primary')
                ui.label('超过「最短静音」的停顿才会被剪掉；剪口两侧保留边距缓冲。').classes('text-xs text-gray-400')
            panels['silence'] = p_silence

            # 裁剪
            with ui.column().classes('w-full gap-2') as p_crop:
                with ui.row().classes('w-full gap-2 no-wrap items-center'):
                    crop_mode = _toolbar_select('cm', {'seconds': '按秒（开始 / 结束时间）', 'percent': '按百分比（0~100%）'},
                                                'seconds', '裁剪方式', 'w-64')
                    with ui.row().classes('gap-2 no-wrap items-center') as crop_sec_row:
                        crop_start = ui.number('开始(秒)', value=0, min=0, step=0.5, precision=2).props(
                            'outlined dense').classes('w-28')
                        crop_end = ui.number('结束(秒)', value=0, min=0, step=0.5, precision=2).props(
                            'outlined dense').classes('w-28')
                    with ui.row().classes('gap-2 no-wrap items-center') as crop_pct_row:
                        pct_start = ui.number('开始(%)', value=0, min=0, max=100, step=1, precision=1).props(
                            'outlined dense').classes('w-28')
                        pct_end = ui.number('结束(%)', value=100, min=0, max=100, step=1, precision=1).props(
                            'outlined dense').classes('w-28')
                    ui.label('「按秒」时结束填 0 表示截到结尾；可视化模式下也可直接拖波形选区。').classes(
                        'text-xs text-gray-400 flex-1')
                crop_pct_row.set_visibility(False)
            panels['crop'] = p_crop

            # 变速
            with ui.column().classes('w-full gap-2') as p_speed:
                with ui.row().classes('w-full gap-2 no-wrap items-center'):
                    speed_sel = _toolbar_select('sp', {'0.5': '0.5×', '0.75': '0.75×', '1': '1×（原速）',
                                                      '1.25': '1.25×', '1.5': '1.5×', '2': '2×', 'custom': '自定义…'},
                                                '1.25', '倍速', 'w-44')
                    custom_speed = ui.number('自定义倍速', value=1.25, min=0.25, max=4, step=0.05, precision=2,
                                             suffix='×').props('outlined dense').classes('w-36')
                    keep_pitch = ui.checkbox('保持原音高', value=True).props('dense color=primary')
                    ui.label('保持原音高只改变速度；取消后音调会跟着变高/变低。').classes('text-xs text-gray-400 flex-1')
                custom_speed.set_visibility(False)

                def on_speed_sel(e):
                    custom_speed.set_visibility(e.value == 'custom')

                speed_sel.on_value_change(on_speed_sel)
            panels['speed'] = p_speed

            # 音量
            with ui.column().classes('w-full gap-2') as p_volume:
                with ui.row().classes('w-full gap-2 no-wrap items-center'):
                    gain = ui.number('增益(dB)', value=0, min=-30, max=30, step=1, precision=1).props(
                        'outlined dense').classes('w-28')
                    normalize = ui.checkbox('峰值归一化至 -1 dBFS', value=False).props('dense color=primary')
                    fade_in = ui.number('淡入(秒)', value=0, min=0, step=0.1, precision=1).props(
                        'outlined dense').classes('w-24')
                    fade_out = ui.number('淡出(秒)', value=0, min=0, step=0.1, precision=1).props(
                        'outlined dense').classes('w-24')
                    limiter = ui.checkbox('软限幅', value=False).props('dense color=primary')
            panels['volume'] = p_volume

            # 格式转换（含视频提取音轨与 AMV 输出）
            with ui.column().classes('w-full gap-1') as p_format:
                ui.label('音频互转；也可从 MP4 / MKV / AVI / MOV 等视频中提取音轨；输出格式选 AMV 可转成播放器视频。').classes(
                    'text-xs text-gray-500')
            panels['format'] = p_format

            for k, p in panels.items():
                p.set_visibility(k == tb['tool'])

        # ---------- 参数读取与工作函数 ----------
        def crop_params():
            s = _fmt_num(0, pct_start.value, 0, 100) if crop_mode.value == 'percent' else _fmt_num(0, crop_start.value, 0)
            e = _fmt_num(100, pct_end.value, 0, 100) if crop_mode.value == 'percent' else _fmt_num(0, crop_end.value, 0)
            return crop_mode.value, s, e

        def audio_filter_for_tool():
            tool = tb['tool']
            if tool == 'silence':
                return C.build_silence_filter(_fmt_num(-40, thr_sel.value, -60, 0),
                                              _fmt_num(0.5, min_sel.value, 0.05, 10),
                                              _fmt_num(0.1, margin_sel.value, 0, 2),
                                              bool(keep_edges.value))
            if tool == 'speed':
                sp = _fmt_num(1.25, custom_speed.value if speed_sel.value == 'custom' else speed_sel.value, 0.25, 4)
                if not (0.25 <= sp <= 4.0):
                    raise C.ConversionError('倍速需要在 0.25× ~ 4× 之间')
                if keep_pitch.value:
                    return ','.join(C._atempo_chain(sp))
                return f'asetrate=44100*{sp:.6f},aresample=44100'
            return None

        def make_work(tool, out_dir):
            br, sr, ch = bitrate.value, sample_rate.value, channels.value
            f = fmt['value']
            if f == 'amv':
                return lambda src: C.convert_to_amv(src, out_dir)
            if tool == 'silence':
                return lambda src: C.remove_silence(src, f, out_dir, bitrate=br, sample_rate=sr, channels=ch,
                                                    threshold_db=_fmt_num(-40, thr_sel.value, -60, 0),
                                                    min_silence=_fmt_num(0.5, min_sel.value, 0.05, 10),
                                                    margin=_fmt_num(0.1, margin_sel.value, 0, 2),
                                                    keep_edges=bool(keep_edges.value))
            if tool == 'crop':
                cm, s, e = crop_params()
                if cm == 'percent':
                    if not (0 <= s < e <= 100):
                        raise C.ConversionError('百分比范围无效：开始需小于结束，且在 0~100 之间')
                elif s < 0 or (e > 0 and e <= s):
                    raise C.ConversionError('时间范围无效：结束时间要大于开始时间（填 0 表示到结尾）')
                return lambda src: C.crop_audio(src, f, out_dir, bitrate=br, sample_rate=sr, channels=ch,
                                                mode=cm, start=s, end=e)
            if tool == 'speed':
                sp = _fmt_num(1.25, custom_speed.value if speed_sel.value == 'custom' else speed_sel.value, 0.25, 4)
                if not (0.25 <= sp <= 4.0):
                    raise C.ConversionError('倍速需要在 0.25× ~ 4× 之间')
                return lambda src: C.change_speed(src, f, out_dir, bitrate=br, sample_rate=sr, channels=ch,
                                                  speed=sp, keep_pitch=bool(keep_pitch.value))
            if tool == 'volume':
                g = _fmt_num(0, gain.value, -30, 30)
                fi = _fmt_num(0, fade_in.value, 0, 600)
                fo = _fmt_num(0, fade_out.value, 0, 600)
                return lambda src: C.adjust_volume(src, f, out_dir, bitrate=br, sample_rate=sr, channels=ch,
                                                   gain_db=g, normalize=bool(normalize.value),
                                                   fade_in=fi, fade_out=fo, limiter=bool(limiter.value))
            return lambda src: C.convert_audio(src, f, out_dir, bitrate=br, sample_rate=sr, channels=ch)

        # ---------- 模式面板：批量处理 ----------
        with ui.column().classes('w-full gap-2') as batch_panel:
            with ui.row().classes('w-full gap-3 no-wrap items-stretch').style('flex-wrap: nowrap'):
                queue = E.FileQueue(C.AUDIO_EXTS | C.VIDEO_EXTS, E.AV_FILETYPES,
                                    '还没有文件。点击「添加文件」或「添加文件夹」开始。')

                def _hook_queue():
                    for name in ('add_paths', 'remove', 'clear'):
                        orig = getattr(queue, name)

                        def wrapped(*args, _orig=orig, **kwargs):
                            r = _orig(*args, **kwargs)
                            refresh_queue_choices()
                            return r

                        setattr(queue, name, wrapped)

                with ui.card().classes('w-[352px] shrink-0 px-3 py-2 surface flex flex-col gap-2'):
                    ui.label('批量处理').classes('panel-title')
                    batch_status = ui.label('添加文件后点击「开始处理」').classes('text-xs text-gray-500 break-words')
                    progress = ui.linear_progress(value=0, show_value=False).classes('w-full')
                    start_btn = ui.button('开始处理', icon='play_arrow').props(
                        'unelevated color=primary no-caps').classes('w-full rounded-lg')
                    retry_btn = ui.button('仅重试失败项', on_click=lambda: retry_failed()).props(
                        'outline color=primary no-caps dense').classes('w-full rounded-lg')
                    zip_btn = ui.button('打包导出 ZIP', on_click=lambda: export_zip()).props(
                        'outline color=primary no-caps dense').classes('w-full rounded-lg')
                    ui.label('提示：ZIP 会打包本次处理的成功结果；输出文件同时保存在输出目录。').classes(
                        'text-xs text-gray-400 leading-relaxed')
            with ui.card().classes('w-full px-3 py-2 surface flex flex-col gap-2'):
                with ui.row().classes('w-full items-center gap-2'):
                    ui.label('处理结果').classes('panel-title')
                    ui.space()
                    result_stats = ui.label('').classes('text-xs text-gray-500')
                    ui.button('打开输出目录', icon='folder_open', on_click=lambda: C.open_folder(get_dir())).props(
                        'flat dense no-caps color=primary')
                with ui.column().classes('w-full max-h-[150px] overflow-y-auto pr-1'):
                    results_col = ui.column().classes('w-full gap-1')
                    with results_col:
                        ui.label('处理记录会显示在这里').classes('text-xs text-gray-400')

            last_batch = {'items': [], 'work': None, 'out_dir': '', 'tool': ''}

            async def do_batch(files, work, out_dir, verb):
                try:
                    os.makedirs(out_dir, exist_ok=True)
                except Exception as ex:
                    _notify(f'无法创建输出目录：{ex}', type='negative')
                    return
                start_btn.disable()
                retry_btn.disable()
                progress.set_value(0)
                results_col.clear()
                last_batch.update({'items': [], 'work': work, 'out_dir': out_dir, 'tool': tb['tool']})
                ok = fail = 0
                for i, src in enumerate(files):
                    batch_status.set_text(f'正在{verb} {i + 1}/{len(files)}：{os.path.basename(src)}')
                    try:
                        out = await run.io_bound(work, src)
                        ok += 1
                        E._append_result_row(results_col, True, src, out, '')
                        last_batch['items'].append({'ok': True, 'src': src, 'out': out, 'err': ''})
                    except Exception as ex:
                        fail += 1
                        E._append_result_row(results_col, False, src, '', str(ex))
                        last_batch['items'].append({'ok': False, 'src': src, 'out': '', 'err': str(ex)})
                    progress.set_value((i + 1) / len(files))
                    await asyncio.sleep(0.02)
                start_btn.enable()
                retry_btn.enable()
                msg = f'{verb}完成：成功 {ok} 个' + (f'，失败 {fail} 个' if fail else '')
                batch_status.set_text(('' if not fail else '') + msg)
                result_stats.set_text(f'成功 {ok} · 失败 {fail}')
                _notify(msg, type='positive' if not fail else 'warning')
                if ok:
                    refresh_library(out_dir)

            async def on_start():
                files = queue.snapshot()
                if not files:
                    _notify('请先添加要处理的文件', type='warning')
                    return
                try:
                    work = make_work(tb['tool'], get_dir())
                except Exception as ex:
                    _notify(str(ex), type='warning')
                    return
                labels = {k: l for k, _, l in TOOLS}
                await do_batch(files, work, get_dir(), labels.get(tb['tool'], '处理'))

            async def retry_failed():
                failed = [x['src'] for x in last_batch['items'] if not x['ok']]
                if not failed or not last_batch['work']:
                    _notify('没有可重试的失败项', type='info')
                    return
                await do_batch(failed, last_batch['work'], last_batch['out_dir'] or get_dir(), '重试')

            def export_zip():
                outs = [x['out'] for x in last_batch['items'] if x['ok'] and os.path.isfile(x['out'])]
                if not outs:
                    _notify('还没有可打包的成功结果', type='warning')
                    return
                target = os.path.join(get_dir(), f'音频工具箱_{time.strftime("%Y%m%d_%H%M%S")}.zip')
                try:
                    with zipfile.ZipFile(target, 'w', zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
                        for p in outs:
                            zf.write(p, os.path.basename(p))
                    _notify(f'已打包 {len(outs)} 个文件：{os.path.basename(target)}', type='positive')
                    batch_status.set_text(f'已打包 {len(outs)} 个结果 -> {target}')
                except Exception as ex:
                    _notify(f'打包失败：{ex}', type='negative')

            start_btn.on('click', on_start)

        # ---------- 模式面板：可视化编辑 ----------
        vs = {'src': None, 'cur': None, 'stack': [], 'dur': 0.0, 'cuts': [], 'sel': [0.0, 0.0], 'busy': False}
        with ui.column().classes('w-full gap-2') as visual_panel:
            with ui.row().classes('w-full items-center gap-2 no-wrap').style('flex-wrap: nowrap'):
                ui.button('选择文件', icon='folder_open', on_click=lambda: choose_visual_file()).props(
                    'unelevated color=primary no-caps dense').classes('shrink-0')
                from_queue = ui.select({'': '从队列选择…'}, value='', label='').props(
                    'outlined dense').classes('w-48 shrink-0')
                vis_lbl = ui.label('未选择文件（支持音频 / 视频）').classes('text-xs text-gray-500 truncate flex-1')
                vis_dur = ui.label('').classes('text-xs text-gray-400 shrink-0')
                ui.html('<audio id="tb-player" controls preload="none" style="width: 220px; height: 34px;"></audio>',
                        sanitize=False).classes('shrink-0')
                preview_btn = ui.button('试听', icon='play_arrow', on_click=lambda: visual_preview()).props(
                    'unelevated color=primary no-caps dense').classes('shrink-0')
                undo_btn = ui.button('撤销', on_click=lambda: visual_undo()).props(
                    'outline color=primary no-caps dense').classes('shrink-0')
                apply_btn = ui.button('应用处理', on_click=lambda: visual_apply()).props(
                    'unelevated color=primary no-caps dense').classes('shrink-0')
                export_btn = ui.button('导出结果', on_click=lambda: visual_export()).props(
                    'outline color=primary no-caps dense').classes('shrink-0')
                sel_input = ui.input(value='').classes('tb-sel-input hidden')

            with ui.card().classes('w-full p-2 surface flex flex-col gap-1').style('height: 300px; flex: none'):
                with ui.row().classes('w-full items-center gap-1 text-xs text-gray-500 px-1'):
                    ui.label('波形 / 选区').classes('font-medium')
                    ui.label('拖动左右手柄选范围；红色区域为待切除静音').classes('text-xs text-gray-400')
                    ui.space()
                    sel_lbl = ui.label('选区：—').classes('text-xs text-gray-400')
                with ui.element('div').classes('wave-box flex-1 min-h-0'):
                    ui.html('<canvas id="tb-wave-canvas" class="wave-canvas"></canvas>', sanitize=False)
            vis_status = ui.label('选择文件后显示波形，可试听、应用处理或撤销。').classes('text-xs text-gray-500')

            def refresh_queue_choices():
                opts = {'': '从队列选择…'}
                for p in queue.snapshot():
                    opts[p] = os.path.basename(p)
                from_queue.set_options(opts)
                from_queue.set_value('')

            def sync_sel_to_inputs():
                if tb['tool'] != 'crop':
                    return
                s, en = vs['sel']
                if crop_mode.value == 'percent' and vs['dur'] > 0:
                    pct_start.set_value(round(s / vs['dur'] * 100, 1))
                    pct_end.set_value(round(en / vs['dur'] * 100, 1))
                else:
                    crop_start.set_value(round(s, 2))
                    crop_end.set_value(round(en, 2) if en < vs['dur'] - 0.01 else 0)

            def sel_changed(e):
                try:
                    d = json.loads(e.value or '{}')
                    s, en = float(d.get('start', 0)), float(d.get('end', 0))
                except (ValueError, TypeError):
                    return
                vs['sel'] = [s, en]
                sel_lbl.set_text(f'选区：{C.fmt_duration(s)} ~ {C.fmt_duration(en)}  ({en - s:.1f} 秒)')
                sync_sel_to_inputs()

            sel_input.on_value_change(sel_changed)

            async def load_visual(path):
                if not path or not os.path.isfile(path):
                    return
                vs['busy'] = True
                vis_status.set_text('正在生成波形…')
                try:
                    data = await run.io_bound(C.get_waveform_peaks, path, 1200)
                    cuts = []
                    if tb['tool'] == 'silence':
                        try:
                            cuts = await run.io_bound(C.detect_silence_ranges, path,
                                                      _fmt_num(-40, thr_sel.value, -60, 0),
                                                      _fmt_num(0.5, min_sel.value, 0.05, 10),
                                                      _fmt_num(0.1, margin_sel.value, 0, 2))
                        except Exception:
                            cuts = []
                    vs.update({'src': path, 'cur': path, 'stack': [], 'dur': data['duration'],
                               'cuts': cuts, 'sel': [0.0, data['duration']]})
                    vis_lbl.set_text(os.path.basename(path))
                    vis_dur.set_text(C.fmt_duration(data['duration']))
                    sel_lbl.set_text(f'选区：0:00 ~ {C.fmt_duration(data["duration"])}')
                    _page_client.run_javascript('document.getElementById("tb-player").removeAttribute("src");')
                    _page_client.run_javascript('window.tbWave.load(' + json.dumps({
                        'peaks': data['peaks'], 'duration': data['duration'], 'cuts': cuts,
                        'selection': [0.0, data['duration']],
                    }) + ')')
                    vis_status.set_text(f'已加载：{os.path.basename(path)}（{C.fmt_duration(data["duration"])}'
                                        + (f'，检测到 {len(cuts)} 段待剪静音）' if tb['tool'] == 'silence' else '）'))
                except Exception as ex:
                    vis_status.set_text(f'加载失败：{ex}')
                    _notify(f'加载波形失败：{ex}', type='negative')
                finally:
                    vs['busy'] = False

            async def choose_visual_file():
                chosen = await run.io_bound(E._pick_files, '选择要可视化编辑的文件', E.AV_FILETYPES)
                if chosen:
                    refresh_queue_choices()
                    asyncio.create_task(load_visual(chosen[0]))

            from_queue.on_value_change(lambda e: asyncio.create_task(load_visual(e.value)) if e.value else None)

            def visual_filter_for_preview():
                """返回短视频试听用的 -af 滤镜串（含裁剪选区、静音/变速/音量处理）。"""
                parts = []
                if tb['tool'] == 'crop' and vs['dur'] > 0:
                    cm, s, e = crop_params()
                    if cm == 'percent':
                        s, e = s / 100 * vs['dur'], e / 100 * vs['dur']
                    if e <= 0:
                        e = vs['dur']
                    if 0 <= s < e <= vs['dur'] + 0.01:
                        parts.append(f'atrim=start={s:.3f}:end={e:.3f},asetpts=PTS-STARTPTS')
                f = None
                if tb['tool'] in ('silence', 'speed'):
                    f = audio_filter_for_tool()
                elif tb['tool'] == 'volume':
                    g = _fmt_num(0, gain.value, -30, 30)
                    if abs(g) > 0.01:
                        parts.append(f'volume={g:+.2f}dB')
                    if limiter.value:
                        parts.append('alimiter=limit=0.891:level=false')
                if isinstance(f, str) and f:
                    parts.append(f)
                return ','.join(parts) if parts else None

            async def visual_preview():
                if not vs['cur'] or vs['busy']:
                    _notify('请先选择文件', type='warning')
                    return
                vis_status.set_text('正在生成试听片段…')
                try:
                    out = os.path.join(PREVIEW_DIR, 'preview.mp3')
                    af = visual_filter_for_preview()
                    await run.io_bound(C.render_preview, vs['cur'], out, af, 0.0, 25.0)
                    _page_client.run_javascript(
                        '(()=>{const a=document.getElementById("tb-player");'
                        'if(a){a.src="/_tb_preview/preview.mp3?t=" + Date.now(); a.play().catch(()=>{});}})()')
                    vis_status.set_text('正在试听当前参数效果（最多 25 秒）')
                except Exception as ex:
                    vis_status.set_text(f'试听失败：{ex}')
                    _notify(f'试听失败：{ex}', type='negative')

            async def visual_apply():
                if not vs['cur'] or vs['busy']:
                    _notify('请先选择文件', type='warning')
                    return
                try:
                    work = make_work(tb['tool'], WORK_DIR)
                except Exception as ex:
                    _notify(str(ex), type='warning')
                    return
                vs['busy'] = True
                apply_btn.disable()
                vis_status.set_text('正在应用处理…')
                try:
                    out = await run.io_bound(work, vs['cur'])
                    vs['stack'].append(vs['cur'])
                    vs['cur'] = out
                    data = await run.io_bound(C.get_waveform_peaks, out, 1200)
                    cuts = []
                    if tb['tool'] == 'silence':
                        try:
                            cuts = await run.io_bound(C.detect_silence_ranges, out,
                                                      _fmt_num(-40, thr_sel.value, -60, 0),
                                                      _fmt_num(0.5, min_sel.value, 0.05, 10),
                                                      _fmt_num(0.1, margin_sel.value, 0, 2))
                        except Exception:
                            cuts = []
                    vs.update({'dur': data['duration'], 'cuts': cuts, 'sel': [0.0, data['duration']]})
                    vis_dur.set_text(C.fmt_duration(data['duration']))
                    sel_lbl.set_text(f'选区：0:00 ~ {C.fmt_duration(data["duration"])}')
                    _page_client.run_javascript('window.tbWave.load(' + json.dumps({
                        'peaks': data['peaks'], 'duration': data['duration'], 'cuts': cuts,
                        'selection': [0.0, data['duration']],
                    }) + ')')
                    vis_status.set_text(f'已应用处理 -> {os.path.basename(out)}（{C.human_size(os.path.getsize(out))}），'
                                        f'可继续处理、撤销或导出')
                except Exception as ex:
                    vis_status.set_text(f'处理失败：{ex}')
                    _notify(f'处理失败：{ex}', type='negative')
                finally:
                    vs['busy'] = False
                    apply_btn.enable()

            async def visual_undo():
                if not vs['stack'] or vs['busy']:
                    _notify('没有可撤销的步骤', type='info')
                    return
                prev = vs['stack'].pop()
                vs['busy'] = True
                vis_status.set_text('正在恢复上一步…')
                try:
                    data = await run.io_bound(C.get_waveform_peaks, prev, 1200)
                    cuts = []
                    if tb['tool'] == 'silence':
                        try:
                            cuts = await run.io_bound(C.detect_silence_ranges, prev,
                                                      _fmt_num(-40, thr_sel.value, -60, 0),
                                                      _fmt_num(0.5, min_sel.value, 0.05, 10),
                                                      _fmt_num(0.1, margin_sel.value, 0, 2))
                        except Exception:
                            cuts = []
                    vs.update({'cur': prev, 'dur': data['duration'], 'cuts': cuts, 'sel': [0.0, data['duration']]})
                    vis_dur.set_text(C.fmt_duration(data['duration']))
                    _page_client.run_javascript('window.tbWave.load(' + json.dumps({
                        'peaks': data['peaks'], 'duration': data['duration'], 'cuts': cuts,
                        'selection': [0.0, data['duration']],
                    }) + ')')
                    vis_status.set_text('已撤销上一步')
                except Exception as ex:
                    vis_status.set_text(f'撤销失败：{ex}')
                finally:
                    vs['busy'] = False

            def visual_export():
                if not vs['cur']:
                    _notify('请先选择并处理文件', type='warning')
                    return
                out_dir = get_dir()
                try:
                    os.makedirs(out_dir, exist_ok=True)
                    ext = os.path.splitext(vs['cur'])[1] or ('.' + fmt['value'])
                    base = os.path.splitext(os.path.basename(vs['src'] or vs['cur']))[0] + '_可视化'
                    target = C.unique_output_path(out_dir, base, ext)
                    if os.path.normcase(os.path.abspath(vs['cur'])) != os.path.normcase(os.path.abspath(target)):
                        shutil.copy2(vs['cur'], target)
                    vis_status.set_text(f'已导出：{target}（{C.human_size(os.path.getsize(target))}）')
                    _notify('导出成功', type='positive')
                    refresh_library(out_dir)
                except Exception as ex:
                    _notify(f'导出失败：{ex}', type='negative')

        # ---------- 切换逻辑 ----------
        def apply_mode(mode):
            eff = 'batch' if (fmt['value'] == 'amv' and mode == 'visual') else mode
            tb['mode'] = eff
            batch_panel.set_visibility(eff == 'batch')
            visual_panel.set_visibility(eff == 'visual')
            if eff != mode:
                mode_sel.set_value(eff)
                if fmt['value'] == 'amv':
                    _notify('AMV 是视频输出，请在「批量处理」模式下转换', type='info')
            if eff == 'visual' and vs['src'] and tb['tool'] == 'silence':
                asyncio.create_task(refresh_visual_cuts())
            if eff == 'visual':
                _page_client.run_javascript('window.tbWave && window.tbWave.draw()')

        def choose_tool(key):
            tb['tool'] = key
            _page_client.run_javascript(
                "document.querySelectorAll('.tb-tool').forEach(el => "
                "el.classList.toggle('active', el.dataset.tool === " + json.dumps(key) + "));")
            for k, p in panels.items():
                p.set_visibility(k == key)
            if fmt['value'] == 'amv':
                fmt_hint.set_text('AMV 视频 · 160×112 · 10fps · 输出目录由下方指定')
            else:
                meta = C.AUDIO_FORMATS.get(fmt['value'], {})
                fmt_hint.set_text(f"{meta.get('label', '')} · {meta.get('desc', '')}")
            if key == 'crop':
                sync_sel_to_inputs()
            apply_mode(mode_sel.value)

        mode_sel.on_value_change(lambda e: apply_mode(e.value))

        async def refresh_visual_cuts():
            if not vs['src']:
                return
            try:
                cuts = await run.io_bound(C.detect_silence_ranges, vs['src'],
                                          _fmt_num(-40, thr_sel.value, -60, 0),
                                          _fmt_num(0.5, min_sel.value, 0.05, 10),
                                          _fmt_num(0.1, margin_sel.value, 0, 2))
                vs['cuts'] = cuts
                _page_client.run_javascript('window.tbWave && window.tbWave.setCuts(' + json.dumps(cuts) + ')')
                vis_status.set_text(f'红色高亮：检测到 {len(cuts)} 段待剪静音')
            except Exception:
                pass

        for widget in (thr_sel, min_sel, margin_sel):
            widget.on_value_change(lambda e: asyncio.create_task(refresh_visual_cuts())
                                   if tb['mode'] == 'visual' and tb['tool'] == 'silence' and vs['src'] else None)

        def sync_sel_to_wave():
            if tb['mode'] != 'visual' or vs['dur'] <= 0:
                return
            cm, s, e = crop_params()
            if cm == 'percent':
                s, e = s / 100 * vs['dur'], e / 100 * vs['dur']
            if e <= 0:
                e = vs['dur']
            if 0 <= s < e <= vs['dur'] + 0.01:
                _page_client.run_javascript(f'window.tbWave && window.tbWave.setSelection({s:.3f}, {e:.3f})')

        for widget in (crop_mode, crop_start, crop_end, pct_start, pct_end):
            widget.on_value_change(lambda e: sync_sel_to_wave())

        _hook_queue()
        refresh_queue_choices()
        for k, p in panels.items():
            p.set_visibility(k == tb['tool'])
        batch_panel.set_visibility(True)
        visual_panel.set_visibility(False)

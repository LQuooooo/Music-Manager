"""在线搜歌页里的「网易云音乐」板块：扫码登录、搜索/解析、下载队列。

依赖 netease_dl（纯 Python 网易云客户端 + 下载队列），不依赖 Node。
"""
import base64
import io
import json
import os

import qrcode
from nicegui import ui, run

import netease_dl as N

_NCM = None


def get_ncm(ctx, get_dl_dir=None):
    """懒加载单例：登录态、设置与任务都持久化在 config_dir/netease_dl.json。"""
    global _NCM
    if _NCM is None:
        cfg_dir = (ctx.get('state') or {}).get('config_dir') or os.path.dirname(os.path.abspath(__file__))
        os.makedirs(cfg_dir, exist_ok=True)
        state_file = os.path.join(cfg_dir, 'netease_dl.json')
        client = N.NeteaseClient()

        def on_files_added(dest):
            fn = ctx.get('on_files_added')
            if fn:
                fn(dest)

        dl = N.Downloader(client, state_file, on_files_added=on_files_added)
        fallback = get_dl_dir() if get_dl_dir else ''
        if fallback and not dl.settings().get('downloadDir'):
            dl.update_settings(downloadDir=fallback)
        _NCM = (client, dl)
    return _NCM


def _status_badge(song):
    fee = int(song.get('fee') or 0)
    if fee == 4:
        return '付费专辑'
    if fee == 1:
        return 'VIP'
    return '免费'


def _fmt_size(n):
    n = int(n or 0)
    if n <= 0:
        return ''
    return f'{n / 1048576:.1f} MB' if n >= 1048576 else f'{n / 1024:.0f} KB'


def _fmt_speed(n):
    n = int(n or 0)
    if n <= 0:
        return ''
    return f'{n / 1048576:.1f} MB/s' if n >= 1048576 else f'{n / 1024:.0f} KB/s'


def _qr_data_uri(text):
    img = qrcode.make(text, box_size=6, border=2)
    buf = io.BytesIO()
    img.save(buf, format='PNG')
    return 'data:image/png;base64,' + base64.b64encode(buf.getvalue()).decode('ascii')


def build_netease_section(ctx, container, get_dl_dir):
    """在 container 内构建网易云下载板块。"""
    client, dl = get_ncm(ctx, get_dl_dir)
    state = ctx['state']

    def open_folder(path):
        try:
            import converter as _C
            _C.open_folder(path)
        except Exception:
            pass

    with container:
        # ---------- 账号栏 ----------
        with ui.row().classes('w-full items-center gap-2 no-wrap callout'):
            ui.icon('account_circle').classes('text-base')
            account_lbl = ui.label('未登录 · 扫码登录后可下载本人账号有权访问的歌曲与无损音质').classes(
                'text-sm text-gray-500 flex-1 truncate')
            qr_btn = ui.button('扫码登录', icon='qr_code_2').props('unelevated color=primary no-caps dense size=sm').classes('shrink-0')
            cookie_btn = ui.button('手动 Cookie', icon='password').props('flat dense no-caps color=primary size=sm').classes('shrink-0')
            logout_btn = ui.button('退出', icon='logout').props('flat dense no-caps color=grey-7 size=sm').classes('shrink-0')
            settings_btn = ui.button('下载设置', icon='settings').props('flat dense no-caps color=primary size=sm').classes('shrink-0')

        # ---------- 搜索 / 链接解析 ----------
        with ui.row().classes('w-full items-center gap-2 no-wrap'):
            mode = ui.toggle({'song': '搜歌曲', 'artist': '搜歌手', 'parse': '链接解析'}, value='song').props(
                'unelevated no-caps dense').classes('shrink-0')
            query = ui.input(placeholder='歌名 / 歌手，或粘贴歌单、专辑、歌手链接与歌曲 ID').props(
                'outlined dense clearable').classes('flex-1')
            quality = ui.select({k: v['label'] for k, v in N.QUALITY_MAP.items()}, value=dl.settings().get('quality', 'lossless'),
                                label='下载音质').props('outlined dense').classes('w-36 shrink-0')
            search_btn = ui.button('搜索', icon='search').props('unelevated color=primary no-caps dense')

        with ui.row().classes('w-full items-center gap-2 no-wrap px-1'):
            result_info = ui.label('输入关键词搜索，或粘贴网易云链接批量解析').classes('text-xs text-gray-500 flex-1 truncate')
            sel_all_btn = ui.button('全选', on_click=lambda: _toggle_all(True)).props('flat dense no-caps color=primary size=sm')
            sel_none_btn = ui.button('清空选择', on_click=lambda: _toggle_all(False)).props('flat dense no-caps color=grey-7 size=sm')
            dl_sel_btn = ui.button('下载所选 (0)', icon='download').props('unelevated color=primary no-caps dense size=sm')

        ne_scroll = ui.scroll_area().classes('w-full flex-1 min-h-0 border border-gray-200 rounded')
        with ne_scroll:
            results_col = ui.column().classes('w-full gap-0 p-1')

        # ---------- 下载队列 ----------
        with ui.row().classes('w-full items-center gap-2 no-wrap pt-2'):
            ui.label('下载队列').classes('panel-title')
            task_stats = ui.label('').classes('text-xs text-gray-500 flex-1 truncate')
            ui.button('全部暂停', icon='pause', on_click=lambda: (dl.pause_all(), refresh_tasks())).props(
                'flat dense no-caps color=primary size=sm')
            ui.button('全部继续', icon='play_arrow', on_click=lambda: (dl.resume_all(), refresh_tasks())).props(
                'flat dense no-caps color=primary size=sm')
            ui.button('清除已完成', icon='delete_sweep', on_click=lambda: (dl.clear_finished(), refresh_tasks())).props(
                'flat dense no-caps color=grey-7 size=sm')

        task_scroll = ui.scroll_area().classes('w-full h-52 min-h-0 border border-gray-200 rounded')
        with task_scroll:
            tasks_col = ui.column().classes('w-full gap-0 p-1')

    # ================================ 状态与列表 ================================
    results = []       # 当前显示的歌曲列表
    selected = {}      # index -> song
    task_rows = {}     # task_id -> dict of widgets
    qr_state = {'timer': None, 'dialog': None, 'key': ''}

    def refresh_account():
        try:
            acc = client.get_account()
        except Exception as e:
            account_lbl.set_text(f'登录状态检测失败：{e}')
            logout_btn.set_visibility(client.has_login_cookie())
            return
        if acc.get('loggedIn'):
            p = acc['profile']
            account_lbl.set_text(f"已登录：{p.get('nickname', '')} · {p.get('vipLabel', '')}")
        else:
            account_lbl.set_text('未登录 · 扫码登录后可下载本人账号有权访问的歌曲与无损音质')
        logout_btn.set_visibility(client.has_login_cookie())

    def update_sel_btn():
        dl_sel_btn.set_text(f'下载所选 ({len(selected)})')
        dl_sel_btn.set_enabled(bool(selected))

    def _toggle_all(on):
        if on:
            for i, s in enumerate(results):
                selected[i] = s
        else:
            selected.clear()
        for i, box in result_boxes.items():
            box.set_value(i in selected)
        update_sel_btn()

    result_boxes = {}

    def render_results(songs, info=''):
        results.clear()
        selected.clear()
        result_boxes.clear()
        results_col.clear()
        results.extend(songs or [])
        result_info.set_text(info or (f'找到 {len(results)} 首歌曲，勾选后可批量下载' if results else '没有找到结果'))
        with results_col:
            if not results:
                ui.label(info or '没有找到匹配的歌曲').classes('text-sm text-gray-500 p-3')
                update_sel_btn()
                return
            for idx, s in enumerate(results):
                with ui.row().classes('result-row w-full no-wrap'):
                    box = ui.checkbox(value=False, on_change=lambda e, i=idx, it=s: _on_check(e, i, it)).props(
                        'dense color=primary').classes('shrink-0')
                    result_boxes[idx] = box
                    with ui.column().classes('flex-1 min-w-0 gap-0'):
                        ui.label(s.get('name') or '（无标题）').classes('text-base font-semibold text-gray-800 truncate')
                        sub = ' · '.join(x for x in (s.get('artist'), s.get('album')) if x)
                        ui.label(sub).classes('text-sm text-gray-500 truncate')
                    badge = _status_badge(s)
                    ui.label(badge).classes('text-xs text-gray-400 shrink-0')
                    ui.button('下载', icon='download', on_click=lambda _, it=s: _start_download([it])).props(
                        'flat dense no-caps color=primary size=sm').classes('shrink-0')
        update_sel_btn()

    def _on_check(e, idx, song):
        if e.value:
            selected[idx] = song
        else:
            selected.pop(idx, None)
        update_sel_btn()

    def _start_download(songs):
        if not songs:
            ui.notify('请先勾选要下载的歌曲', type='warning')
            return
        q = quality.value or 'lossless'
        created = dl.add_tasks(songs, q)
        new = [t for t in created if t.get('status') == 'queued']
        ui.notify(f'已加入下载队列 {len(new)} 首' + (f'（{len(created) - len(new)} 首已在队列中）' if len(new) != len(created) else ''),
                  type='positive' if new else 'info')
        refresh_tasks()

    # ================================ 扫码 / Cookie / 设置 ================================
    def close_qr():
        if qr_state['timer']:
            qr_state['timer'].deactivate()
            qr_state['timer'] = None
        if qr_state['dialog']:
            qr_state['dialog'].close()
            qr_state['dialog'] = None

    def start_qr_poll(key):
        if qr_state['timer']:
            qr_state['timer'].deactivate()
        qr_state['key'] = key

        def poll():
            try:
                st = client.check_qr(key)
                code = st.get('code')
                if code == 803:
                    qr_state['status'].set_text('登录成功，正在获取账号信息…')
                    close_qr()
                    refresh_account()
                    ui.notify('网易云登录成功', type='positive')
                    return
                if code == 800:
                    qr_state['status'].set_text('二维码已过期，请点「刷新二维码」')
                    qr_state['timer'].deactivate()
                elif code == 802:
                    qr_state['status'].set_text('已扫码，请在手机网易云 App 中确认登录…')
                else:
                    qr_state['status'].set_text('等待扫码：请用手机网易云 App 扫描二维码')
            except Exception as e:
                qr_state['status'].set_text(f'查询登录状态失败：{e}')

        qr_state['timer'] = ui.timer(2.0, poll)

    async def open_qr_dialog():
        try:
            info = await run.io_bound(client.get_qr_key)
        except Exception as e:
            ui.notify(f'获取登录二维码失败：{e}', type='negative')
            return
        close_qr()
        with ui.dialog() as dlg, ui.card().classes('p-5 surface items-center gap-3'):
            ui.label('网易云扫码登录').classes('panel-title')
            qr_state['img'] = ui.image(_qr_data_uri(info['qrUrl'])).classes('w-48 h-48 bg-white rounded')
            qr_state['status'] = ui.label('等待扫码：请用手机网易云 App 扫描二维码').classes('text-sm text-gray-500')
            with ui.row().classes('w-full justify-end gap-2'):
                ui.button('刷新二维码', on_click=refresh_qr).props('flat dense no-caps color=primary size=sm')
                ui.button('取消', on_click=close_qr).props('flat dense no-caps color=grey-7 size=sm')
        qr_state['dialog'] = dlg
        dlg.open()
        start_qr_poll(info['unikey'])

    async def refresh_qr():
        close_qr()
        await open_qr_dialog()

    def open_cookie_dialog():
        with ui.dialog() as dlg, ui.card().classes('p-5 surface w-96 gap-3'):
            ui.label('手动导入 Cookie').classes('panel-title')
            ui.label('从已登录的网易云网页版复制完整 Cookie（必须包含 MUSIC_U），仅保存在本机。').classes(
                'text-xs text-gray-500 leading-relaxed')
            txt = ui.textarea(placeholder='MUSIC_U=...; __csrf=...; NMTID=...').props('outlined').classes('w-full h-28')
            with ui.row().classes('w-full justify-end gap-2'):
                ui.button('取消', on_click=dlg.close).props('flat dense no-caps color=grey-7 size=sm')

                def confirm():
                    try:
                        client.import_cookie_string(txt.value or '')
                        refresh_account()
                        dlg.close()
                        ui.notify('Cookie 已导入', type='positive')
                    except Exception as e:
                        ui.notify(str(e), type='negative')

                ui.button('导入并校验', on_click=confirm).props('unelevated dense no-caps color=primary size=sm')
        dlg.open()

    def open_settings_dialog():
        s = dl.settings()
        with ui.dialog() as dlg, ui.card().classes('p-5 surface w-[440px] gap-3'):
            ui.label('网易云下载设置').classes('panel-title')
            q_sel = ui.select({k: v['label'] for k, v in N.QUALITY_MAP.items()}, value=s.get('quality', 'lossless'),
                              label='默认音质').props('outlined dense').classes('w-full')
            conc = ui.select({1: '1', 2: '2', 3: '3', 4: '4', 5: '5'}, value=int(s.get('concurrency') or 2),
                             label='同时下载数').props('outlined dense').classes('w-full')
            naming = ui.input('命名模板', value=s.get('naming') or '{name} - {artist}').props(
                'outlined dense').classes('w-full')
            ui.label('可用变量：{name} {artist} {album} {id}；扩展名自动按实际音频格式追加').classes(
                'text-xs text-gray-500')
            wt = ui.checkbox('写入标题 / 歌手 / 专辑 / 封面标签', value=bool(s.get('writeTags', True))).props('dense color=primary')
            sl = ui.checkbox('同时保存同名 .lrc 歌词', value=bool(s.get('saveLyric', True))).props('dense color=primary')
            dl_dir = ui.input('下载目录', value=s.get('downloadDir') or get_dl_dir()).props('outlined dense').classes('w-full')
            with ui.row().classes('w-full items-center gap-2'):
                async def choose():
                    from extra_pages import _pick_folder
                    d = await run.io_bound(_pick_folder, dl_dir.value or get_dl_dir(), '选择网易云下载目录')
                    if d:
                        dl_dir.set_value(d)
                ui.button('选择目录', icon='folder_open', on_click=choose).props('flat dense no-caps color=primary size=sm')
                ui.button('打开目录', icon='open_in_new', on_click=lambda: open_folder(dl_dir.value)).props(
                    'flat dense no-caps color=primary size=sm')
            with ui.row().classes('w-full justify-end gap-2'):
                ui.button('取消', on_click=dlg.close).props('flat dense no-caps color=grey-7 size=sm')

                def save():
                    d = (dl_dir.value or '').strip()
                    if not d:
                        ui.notify('请设置下载目录', type='warning')
                        return
                    dl.update_settings(quality=q_sel.value, concurrency=int(conc.value), naming=(naming.value or '').strip(),
                                       writeTags=wt.value, saveLyric=sl.value, downloadDir=d)
                    quality.set_value(q_sel.value)
                    state['download_dir'] = d
                    ctx['save_layout']()
                    dlg.close()
                    ui.notify('设置已保存', type='positive')
                ui.button('保存', on_click=save).props('unelevated dense no-caps color=primary size=sm')
        dlg.open()

    qr_btn.on('click', open_qr_dialog)
    cookie_btn.on('click', open_cookie_dialog)
    settings_btn.on('click', open_settings_dialog)

    def do_logout():
        client.clear_login()
        refresh_account()
        ui.notify('已退出登录（本地登录凭据已清除）', type='info')
    logout_btn.on('click', do_logout)

    # ================================ 搜索 / 解析 ================================
    async def do_search():
        q = (query.value or '').strip()
        if not q:
            ui.notify('请输入关键词或网易云链接', type='warning')
            return
        kind = mode.value
        search_btn.disable()
        result_info.set_text('正在请求网易云…')
        try:
            if kind == 'song':
                res = await run.io_bound(client.search_songs, q, 30, 0)
                songs = res['songs']
                render_results(songs, f"找到 {res['total']} 首结果（显示前 {len(songs)} 首），勾选后下载")
            elif kind == 'artist':
                artists = await run.io_bound(client.search_artists, q, 10)
                if not artists:
                    render_results([], '没有找到歌手')
                    return
                render_results([], f'找到 {len(artists)} 位歌手，点击「查看歌曲」加载热门曲目')
                results_col.clear()
                with results_col:
                    for a in artists:
                        with ui.row().classes('result-row w-full no-wrap'):
                            ui.icon('person').classes('text-xl text-gray-400 shrink-0')
                            with ui.column().classes('flex-1 min-w-0 gap-0'):
                                ui.label(a.get('name') or '').classes('text-base font-semibold text-gray-800 truncate')
                                ui.label(f"{a.get('music_size', 0)} 首歌曲 · {a.get('album_size', 0)} 张专辑").classes(
                                    'text-sm text-gray-500 truncate')
                            ui.button('查看歌曲', on_click=lambda _, it=a: load_artist(it)).props(
                                'unelevated dense no-caps color=primary size=sm')
                            ui.button('主页', on_click=lambda _, u=a.get('page_url'): ui.run_javascript(
                                f'window.open({json.dumps(u)}, "_blank");')).props('flat dense no-caps color=grey-7 size=sm')
            else:
                resources = N.parse_resources(q)
                if not resources:
                    render_results([], '未识别到有效的歌曲 / 歌单 / 专辑 / 歌手链接或 ID')
                    return
                result_info.set_text(f'正在解析 {len(resources)} 个链接…')
                songs, notes = await run.io_bound(_parse_resources, resources)
                render_results(songs, ' · '.join(notes[:3]) if notes else f'共解析出 {len(songs)} 首歌曲')
        except Exception as e:
            render_results([], f'请求失败：{e}')
            ui.notify(f'请求失败：{e}', type='negative')
        finally:
            search_btn.enable()

    def _parse_resources(resources):
        songs, notes, seen = [], [], set()
        for r in resources:
            url = r.get('url') or ''
            if r['type'] == 'short':
                url = client.resolve_redirect(url)
                r2 = N.classify_music_url(url) or {}
                if not r2.get('id'):
                    notes.append(f'短链无法解析：{url[:40]}')
                    continue
                r = r2
            try:
                typ = r['type']
                if typ == 'song':
                    part = client.get_song_detail([r['id']])
                    label = f'歌曲 {r["id"]}'
                elif typ == 'playlist':
                    d = client.get_playlist(r['id'])
                    part, label = d['songs'], d['info']['name']
                elif typ == 'album':
                    d = client.get_album(r['id'])
                    part, label = d['songs'], d['info']['name']
                else:
                    d = client.get_artist_songs(r['id'])
                    part, label = d['songs'], d['info']['name']
                added = 0
                for s in part:
                    if s['id'] not in seen:
                        seen.add(s['id'])
                        songs.append(s)
                        added += 1
                notes.append(f'{label} +{added}')
            except Exception as e:
                notes.append(f"{r['type']}:{r['id']} 失败（{e}）")
        return songs, notes

    async def load_artist(artist):
        result_info.set_text(f"正在加载 {artist.get('name', '')} 的热门歌曲…")
        try:
            d = await run.io_bound(client.get_artist_songs, artist['id'])
            render_results(d['songs'], f"{d['info']['name']} · 热门歌曲 {len(d['songs'])} 首")
        except Exception as e:
            render_results([], f'加载失败：{e}')

    search_btn.on('click', do_search)
    query.on('keydown.enter', lambda: do_search())
    dl_sel_btn.on('click', lambda: _start_download([selected[k] for k in sorted(selected)]))

    # ================================ 任务队列刷新 ================================
    STATUS_TEXT = {
        'queued': '排队中', 'resolving': '解析地址…', 'downloading': '下载中',
        'tagging': '写入标签…', 'done': '已完成', 'paused': '已暂停',
        'error': '失败', 'cancelled': '已取消', 'skipped': '已存在跳过',
    }

    def make_task_row(t):
        row = {}
        with ui.row().classes('result-row w-full no-wrap').props(f'data-task="{t["id"]}"'):
            with ui.column().classes('flex-1 min-w-0 gap-0'):
                row['title'] = ui.label('').classes('text-sm font-medium text-gray-800 truncate')
                row['sub'] = ui.label('').classes('text-xs text-gray-500 truncate')
                row['prog'] = ui.linear_progress(value=0, show_value=False).classes('w-full h-1')
            with ui.row().classes('gap-1 shrink-0 items-center'):
                row['pause'] = ui.button('暂停', icon='pause', on_click=lambda _, tid=t['id']: (dl.pause_task(tid), refresh_tasks())).props(
                    'flat dense no-caps color=primary size=xs')
                row['resume'] = ui.button('继续', icon='play_arrow', on_click=lambda _, tid=t['id']: (dl.resume_task(tid), refresh_tasks())).props(
                    'flat dense no-caps color=primary size=xs')
                row['retry'] = ui.button('重试', icon='replay', on_click=lambda _, tid=t['id']: (dl.retry_task(tid), refresh_tasks())).props(
                    'flat dense no-caps color=primary size=xs')
                row['cancel'] = ui.button('取消', icon='close', on_click=lambda _, tid=t['id']: (dl.cancel_task(tid), refresh_tasks())).props(
                    'flat dense no-caps color=grey-7 size=xs')
                row['open'] = ui.button('定位', icon='folder_open', on_click=lambda _, p=t.get('filePath', ''): open_folder(os.path.dirname(p) if p else '')).props(
                    'flat dense no-caps color=primary size=xs')
                row['remove'] = ui.button('移除', icon='delete', on_click=lambda _, tid=t['id']: (dl.remove_task(tid), refresh_tasks())).props(
                    'flat dense no-caps color=grey-7 size=xs')
        return row

    def update_task_row(row, t):
        s = t.get('status', '')
        song = t.get('song') or {}
        name = f"{song.get('name', '')} - {song.get('artist', '')}"
        row['title'].set_text(name)
        extra = STATUS_TEXT.get(s, s)
        if s in ('downloading', 'tagging'):
            extra += f" · {t.get('progress', 0):.1f}%"
            if t.get('speed'):
                extra += f" · {_fmt_speed(t['speed'])}"
            extra += f" · {_fmt_size(t.get('received'))}/{_fmt_size(t.get('total'))}"
        if t.get('actualLevel'):
            extra += f" · {N.quality_label(t['actualLevel'])}"
            if t.get('actualBr'):
                extra += f" {int(t['actualBr']) // 1000}k"
        detail = t.get('error') or t.get('note') or t.get('message') or ''
        row['sub'].set_text((extra + (' · ' + detail if detail else ''))[:200])
        row['prog'].set_value(float(t.get('progress') or 0) / 100.0)
        active = s in ('queued', 'resolving', 'downloading', 'tagging')
        row['pause'].set_visibility(active)
        row['resume'].set_visibility(s == 'paused')
        row['retry'].set_visibility(s == 'error')
        row['cancel'].set_visibility(active)
        row['open'].set_visibility(bool(t.get('filePath')) and s in ('done', 'skipped'))
        row['remove'].set_visibility(not active)

    def refresh_tasks():
        if ctx.get('current_page') not in (None, 'search'):
            return
        tasks = dl.snapshot()
        st = dl.stats()
        task_stats.set_text(
            f"共 {st['total']} 项 · 进行中 {st.get('resolving', 0) + st.get('downloading', 0) + st.get('tagging', 0)}"
            f" · 完成 {st.get('done', 0)} · 失败 {st.get('error', 0)}")
        ids = [t['id'] for t in tasks]
        if not tasks:
            if getattr(refresh_tasks, '_empty', True) is not True:
                tasks_col.clear()
                with tasks_col:
                    ui.label('暂无下载任务').classes('text-sm text-gray-500 p-3')
                refresh_tasks._empty = True
                refresh_tasks._order = []
                task_rows.clear()
            return
        refresh_tasks._empty = False
        if ids != getattr(refresh_tasks, '_order', []):
            tasks_col.clear()
            task_rows.clear()
            with tasks_col:
                for t in tasks:
                    task_rows[t['id']] = make_task_row(t)
            refresh_tasks._order = ids
        for t in tasks:
            update_task_row(task_rows[t['id']], t)

    refresh_tasks._empty = None
    refresh_tasks._order = []
    ui.timer(0.6, refresh_tasks)
    refresh_account()
    update_sel_btn()
    refresh_tasks()

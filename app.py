import asyncio
import base64
import concurrent.futures
import html
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.parse
import urllib.request
import uuid
from multiprocessing import freeze_support
from PIL import Image  # noqa: F402  封面标准化（此前缺失，相关功能会静默失败）
import win32clipboard  # noqa: F402  复制封面到系统剪贴板

try:
    from send2trash import send2trash as _send2trash
    _HAS_TRASH = True
except Exception:  # 打包环境缺依赖时退化为永久删除（对话框里会提示）
    _HAS_TRASH = False

# ===== 原生窗口引导（必须放在导入 nicegui 之前）=====
# NiceGUI 自带 native 模式会再 spawn 一个进程来建窗口，而那个进程要把整个 nicegui
# 重新导入一遍（约 4 秒），所以窗口要等 8 秒多才出现。现在改为：父进程在这里先 spawn
# 一个只依赖 pywebview 的轻量窗口子进程（立刻显示启动画面），父进程再导入 nicegui、
# 起本地服务；服务就绪后子进程把窗口导航到真实页面。子进程入口 native_window.run_child
# 同样不导入 nicegui，整个启动过程 nicegui 只被导入一次。
_boot_dir = os.path.dirname(sys.executable) if getattr(sys, 'frozen', False) else os.path.dirname(os.path.abspath(__file__))
if _boot_dir not in sys.path:
    sys.path.insert(0, _boot_dir)
import native_window as _native_win

if os.environ.get(_native_win.ENV_CHILD) == '1':
    try:
        sys.exit(_native_win.run_child())
    except SystemExit:
        raise
    except Exception:
        try:
            import traceback
            with open(os.path.join(_native_win.base_dir(), 'error.log'), 'a', encoding='utf-8') as _ef:
                _ef.write(traceback.format_exc() + '\n')
        except Exception:
            pass
        sys.exit(1)

import palette  # noqa: E402  调色盘：预设配色 + 自选颜色派生 CSS 变量

_NATIVE_WINDOW = None
if __name__ == '__main__' or os.environ.get('MP3_PYD_BOOT') == '1':
    _adopt = os.environ.get(_native_win.ENV_ADOPT)
    _adopt_pid = os.environ.get(_native_win.ENV_CHILD_PID)
    if _adopt and _adopt_pid:
        # 启动器（launcher.py）已在导入 nicegui 之前把轻量窗口起好了，这里直接沿用，不再重建
        _NATIVE_WINDOW = {'pid': int(_adopt_pid), 'port': int(_adopt)}
        _native_win.trace(f'app.py adopt window pid={_adopt_pid} port={_adopt}')
    else:
        try:
            _w = _native_win.spawn_window('MP3 管理器', 1400, 900)
            _NATIVE_WINDOW = {'pid': _w['proc'].pid, 'port': _w['port']}
            _native_win.trace(f'app.py spawn done, nicegui_imported={"nicegui" in sys.modules}')
        except Exception:
            _NATIVE_WINDOW = None

from nicegui import app as ng_app, ui, events, run

import audio_tags

DEFAULT_MUSIC_DIR = os.path.join(os.path.expanduser('~'), 'Music')
DEFAULT_LAYOUT = {
    'sidebar': 15, 'split': 50, 'cover_size': 192, 'compact': False,
    'font_scale': 100, 'theme': 'light', 'accent': '#e63946',
    'palette': '', 'custom_color': '#e63946', 'custom_mode': 'light',
    'default_music_dir': DEFAULT_MUSIC_DIR, 'config_dir': '',
    'tool_output_dir': '', 'download_dir': '',
    # 音乐库读取选项：是否递归子文件夹、层级(0=全部)、排序(name/mtime/size)、忽略隐藏、显示子文件夹名
    'read_subfolders': True, 'read_depth': 0, 'read_sort': 'name',
    'read_ignore_hidden': True, 'read_show_folder': True,
    'folder_browse': True, 'view_mode': 'both',
}
READ_DEPTH_OPTIONS = [(0, '全部层级'), (1, '仅 1 层'), (2, '仅 2 层'), (3, '仅 3 层')]
READ_SORT_OPTIONS = [('name', '文件名（自然排序）'), ('mtime', '修改时间（最新在前）'), ('size', '文件大小（最大在前）')]
APP_DIR = os.path.dirname(sys.executable) if getattr(sys, 'frozen', False) else os.path.dirname(os.path.abspath(__file__))
CONFIG_POINTER = os.path.join(APP_DIR, 'config_location.txt')
APP_VERSION = 'v1.0.1'
ERROR_LOG_FILE = os.path.join(APP_DIR, 'error.log')


def _trace(msg):
    """调试用时间线：仅当设置了环境变量 MP3_WIN_TRACE（指向文件）时记录，平时零开销。"""
    path = os.environ.get('MP3_WIN_TRACE')
    if not path:
        return
    try:
        with open(path, 'a', encoding='utf-8') as f:
            f.write(f'{time.time():.3f} [{os.getpid()}] {msg}\n')
    except Exception:
        pass


def log_error(text):
    """把异常详情追加写入 error.log（超过 512KB 自动截断保留后半段）。"""
    try:
        stamp = time.strftime('%Y-%m-%d %H:%M:%S')
        entry = f'[{stamp}]\n{text.rstrip()}\n\n'
        try:
            if os.path.getsize(ERROR_LOG_FILE) > 512 * 1024:
                with open(ERROR_LOG_FILE, 'r', encoding='utf-8', errors='replace') as f:
                    old = f.read()[-128 * 1024:]
                with open(ERROR_LOG_FILE, 'w', encoding='utf-8') as f:
                    f.write(old)
        except OSError:
            pass
        with open(ERROR_LOG_FILE, 'a', encoding='utf-8') as f:
            f.write(entry)
    except Exception:
        pass


def copy_text_to_clipboard(text, message='已复制到剪贴板'):
    try:
        ui.run_javascript('navigator.clipboard && navigator.clipboard.writeText(' + json.dumps(str(text)) + ')')
        if message:
            ui.notify(message, type='positive')
    except Exception:
        pass

def resolve_config_dir():
    try:
        if os.path.isfile(CONFIG_POINTER):
            with open(CONFIG_POINTER, encoding='utf-8') as f:
                d = f.read().strip()
            if d and os.path.isdir(d):
                return d
    except Exception:
        pass
    return APP_DIR

CONFIG_DIR = resolve_config_dir()
CONFIG_FILE = os.path.join(CONFIG_DIR, 'layout.json')

_logo_uri_cache = None


def _logo_data_uri():
    """软件图标（黑圆底 + 白环 + 双音符）的 data URI，顶部导航品牌用；读不到就返回空串。"""
    global _logo_uri_cache
    if _logo_uri_cache is None:
        _logo_uri_cache = ''
        for base in (APP_DIR, _boot_dir):
            p = os.path.join(base, 'logo.png')
            try:
                if os.path.isfile(p):
                    with open(p, 'rb') as f:
                        _logo_uri_cache = 'data:image/png;base64,' + base64.b64encode(f.read()).decode('ascii')
                    break
            except Exception:
                pass
    return _logo_uri_cache

if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)
import extra_pages  # noqa: E402  在线搜歌等页面
import toolbox_page  # noqa: E402  音频工具箱（双模式 + 波形可视化）

def _palette_default_id(theme):
    """还没选过调色盘时，按明暗模式挑内置主题。"""
    if theme == 'auto':
        return 'system'
    return 'ink' if theme == 'dark' else 'paper'

def normalize_palette(d):
    """把配置里的调色盘字段整理成合法状态（兼容没有 palette 字段的旧 layout.json）。"""
    if not palette.is_valid_hex(d.get('accent') or ''):
        d['accent'] = palette.DEFAULT_ACCENT
    if d.get('theme') not in ('light', 'dark', 'auto'):
        d['theme'] = 'light'
    if not palette.is_valid_hex(d.get('custom_color') or ''):
        d['custom_color'] = palette.DEFAULT_ACCENT
    if d.get('custom_mode') not in ('light', 'dark'):
        d['custom_mode'] = 'dark' if d.get('theme') == 'dark' else 'light'
    pid = d.get('palette') or ''
    if pid != palette.CUSTOM_ID and pid not in palette.PALETTE_BY_ID:
        pid = _palette_default_id(d['theme'])
    if pid == palette.CUSTOM_ID:
        d['palette'] = pid
        d['theme'] = d['custom_mode']
        d['accent'] = palette.accent_for(palette.CUSTOM_ID, d['custom_color'], d['custom_mode'])
    else:
        entry = palette.PALETTE_BY_ID[pid]
        d['palette'] = pid
        d['theme'] = 'auto' if entry['mode'] == 'auto' else entry['mode']
        d['accent'] = entry['accent']
    return d

def load_layout():
    try:
        with open(CONFIG_FILE, encoding='utf-8') as f:
            data = json.load(f)
        merged = {**DEFAULT_LAYOUT, **{k: data[k] for k in DEFAULT_LAYOUT if k in data}}
    except Exception:
        merged = dict(DEFAULT_LAYOUT)
    if not merged.get('config_dir'):
        merged['config_dir'] = CONFIG_DIR
    merged = normalize_palette(merged)
    # 读取选项兜底（兼容旧的 layout.json）
    merged['read_subfolders'] = bool(merged.get('read_subfolders', True))
    try:
        merged['read_depth'] = int(merged.get('read_depth') or 0)
    except (TypeError, ValueError):
        merged['read_depth'] = 0
    if merged['read_depth'] not in [k for k, _ in READ_DEPTH_OPTIONS]:
        merged['read_depth'] = 0
    if merged.get('read_sort') not in [k for k, _ in READ_SORT_OPTIONS]:
        merged['read_sort'] = 'name'
    merged['read_ignore_hidden'] = bool(merged.get('read_ignore_hidden', True))
    merged['read_show_folder'] = bool(merged.get('read_show_folder', True))
    merged['folder_browse'] = bool(merged.get('folder_browse', True))
    if merged.get('view_mode') not in ('both', 'folders', 'songs'):
        merged['view_mode'] = 'both'
    return merged

_state_layout = load_layout()
state = {
    'folder_path': _state_layout.get('default_music_dir') or DEFAULT_MUSIC_DIR,
    'mp3_files': [],
    'mp3_folders': {},
    'media_signatures': {},
    'selected_file': None,
    'checked_files': set(),
    'auto_renumber': True,
    'media_flags': {},
    'active_page': 'library',
    'current_dir': '',
    'clip': None,  # 右键剪切/复制剪贴板：{'op': 'copy'|'cut', 'paths': [相对路径…]}
    **_state_layout,
}

def _atomic_write_text(path, text):
    """先关闭同目录临时文件，再原子替换，避免中断时截断原配置。"""
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile('w', dir=os.path.dirname(path), encoding='utf-8',
                                         delete=False, suffix='.tmp') as f:
            temp_path = f.name
            f.write(text)
        os.replace(temp_path, path)
    finally:
        if temp_path and os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError as ex:
                log_error(f'清理临时配置失败 {temp_path}: {ex}')

def _write_layout(path, config_dir):
    data = {k: state[k] for k in DEFAULT_LAYOUT}
    data['config_dir'] = config_dir
    _atomic_write_text(path, json.dumps(data, ensure_ascii=False))

def save_layout():
    try:
        _write_layout(CONFIG_FILE, CONFIG_DIR)
        return True
    except (OSError, TypeError, ValueError) as ex:
        log_error(f'保存设置失败 {CONFIG_FILE}: {ex}')
        ui.notify(f'设置未能保存：{ex}', type='negative')
        return False

def sync_palette_state(palette_id=None, custom_color=None, custom_mode=None):
    """切换调色盘 / 自选颜色时同步 state 里的 palette / theme / accent / custom_*。"""
    if palette_id:
        state['palette'] = palette_id
    if palette.is_valid_hex(custom_color):
        state['custom_color'] = custom_color.lower()
    if custom_mode in ('light', 'dark'):
        state['custom_mode'] = custom_mode
    return normalize_palette(state)

def apply_theme_to_page():
    tokens = palette.tokens_for(state.get('palette'), state.get('custom_color'), state.get('custom_mode'))
    ui.run_javascript(
        f'applyTheme({json.dumps(state["theme"])}, {json.dumps(state["accent"])}, {int(state["font_scale"])}, '
        f'{json.dumps(tokens)}, {json.dumps(state.get("palette") or "paper")}, '
        f'{json.dumps(state.get("custom_color") or "")});')

TEMP_PREFIX = '__wb_tmp_'
NETEASE_HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                  '(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
    'Referer': 'https://music.163.com/',
}

# ================= 本地播放：音频流路由（支持 Range，拖动进度条可跳转） =================
from fastapi import Request as _FastRequest  # noqa: E402
from fastapi.responses import FileResponse as _FileResponse, Response as _PlainResponse  # noqa: E402

def _resolve_lib_file(file):
    """把相对路径解析到音乐库内的绝对路径；越界 / 非法返回 None。"""
    folder = state.get('folder_path') or ''
    if not file or not folder:
        return None
    parts = file.replace('\\', '/').split('/')
    if file.startswith(('/', '\\')) or '..' in parts or ':' in parts[0]:
        return None
    folder_abs = os.path.abspath(folder)
    full_abs = os.path.abspath(os.path.join(folder_abs, *parts))
    try:
        inside = os.path.commonpath([os.path.normcase(folder_abs), os.path.normcase(full_abs)]) == os.path.normcase(folder_abs)
    except ValueError:
        inside = False
    if not inside:
        return None
    return full_abs


@ng_app.get('/api/audio')
def _api_audio(request: _FastRequest, file: str = ''):
    full_abs = _resolve_lib_file(file)
    if not full_abs or not os.path.isfile(full_abs) or not audio_tags.is_library_audio(full_abs):
        return _PlainResponse(status_code=404)
    media_type = audio_tags.MIME_TYPES.get(audio_tags.ext_of(full_abs), 'application/octet-stream')
    return _FileResponse(full_abs, media_type=media_type)


@ng_app.get('/api/npinfo')
def _api_npinfo(request: _FastRequest, file: str = ''):
    """播放页信息：标题 / 歌手 / 专辑 + 歌词（优先同名 .lrc，其次嵌入歌词）。"""
    full_abs = _resolve_lib_file(file)
    if not full_abs or not os.path.isfile(full_abs):
        return _PlainResponse(status_code=404)
    tags = audio_tags.read_tags(full_abs) or {}
    lrc = ''
    lrc_path = os.path.splitext(full_abs)[0] + '.lrc'
    if os.path.isfile(lrc_path):
        for _enc in ('utf-8', 'gbk'):
            try:
                with open(lrc_path, encoding=_enc) as _f:
                    lrc = _f.read()
                break
            except (OSError, UnicodeDecodeError):
                continue
    if not lrc:
        lrc = tags.get('lyrics') or ''
    title = tags.get('title') or os.path.basename(file.replace('\\', '/'))
    return {'title': title, 'artist': tags.get('artist') or '',
            'album': tags.get('album') or '', 'lrc': lrc}


@ng_app.get('/api/cover')
def _api_cover(request: _FastRequest, file: str = '', blur: int = 0):
    full_abs = _resolve_lib_file(file)
    if not full_abs or not os.path.isfile(full_abs):
        return _PlainResponse(status_code=404)
    img, mime = audio_tags.get_cover(full_abs)
    if not img:
        return _PlainResponse(status_code=404)
    if blur:
        # 播放页氛围背景：返回一张预先模糊好的 48px 小图，前端放大铺满即可。
        # 不用 CSS filter: blur() 实时模糊整屏大图层——WebView2（Chromium 133）上
        # 那种做法既吃 GPU 又会让底部播放条出现花屏/色块。
        try:
            from PIL import ImageFilter
            im = Image.open(io.BytesIO(img)).convert('RGB')
            w = 48
            h = max(1, round(im.height * w / max(1, im.width)))
            im = im.resize((w, h), Image.BILINEAR).filter(ImageFilter.GaussianBlur(5))
            buf = io.BytesIO()
            im.save(buf, 'JPEG', quality=72)
            return _PlainResponse(content=buf.getvalue(), media_type='image/jpeg',
                                  headers={'Cache-Control': 'public, max-age=600'})
        except Exception:
            pass
    return _PlainResponse(content=img, media_type=mime or 'image/jpeg')

# ================= 基础工具：排序与文件加载 =================
def natural_sort_key(name):
    """自然排序：让 '2. A.mp3' 排在 '10. B.mp3' 前面，而不是按字符逐位比较。"""
    return [(0, int(part)) if part.isdigit() else (1, part.casefold())
            for part in re.split(r'(\d+)', name)]

def rel_dir_of(rel_name):
    """相对路径所在的子文件夹（统一 '/' 分隔），根目录下返回 ''。"""
    return rel_name.replace('\\', '/').rpartition('/')[0]

def rel_base_of(rel_name):
    """相对路径的文件名部分。"""
    return rel_name.replace('\\', '/').rpartition('/')[2]

def join_rel(rel_dir, name):
    return f'{rel_dir}/{name}' if rel_dir else name

def song_display(rel_name):
    """列表卡片显示用：文件名 + 所在子文件夹（目录浏览模式已进入文件夹，不再拼前缀）。"""
    base, d = rel_base_of(rel_name), rel_dir_of(rel_name)
    if not browsing_folders() and d and state.get('read_show_folder', True):
        return base, d
    return base, ''

def browsing_folders():
    """是否按文件夹逐级浏览（显示文件夹卡片，点开进入）。"""
    return bool(state.get('folder_browse', True)) and bool(state.get('read_subfolders', True))

def current_view():
    """当前视图：both（文件夹+音乐）/ folders（仅文件夹）/ songs（仅音乐）。"""
    return (state.get('view_mode') or 'both') if browsing_folders() else 'songs'

def visible_files():
    """当前视图里应显示的音频相对路径列表。"""
    vm = current_view()
    if vm == 'folders':
        return []
    d = state.get('current_dir') or ''
    if vm == 'songs':
        prefix = d + '/' if d else ''
        return [f for f in state['mp3_files'] if f.startswith(prefix)]
    return [f for f in state['mp3_files'] if rel_dir_of(f) == d]

def on_view_change(e):
    state['view_mode'] = e.value or 'both'
    save_layout()
    render_list.refresh()
    render_editor.refresh()
    try:
        ui.run_javascript('window.__pb && window.__pb.updatePlaylist && window.__pb.updatePlaylist();')
    except Exception:
        pass

def direct_subdirs():
    """目录快照包含空目录，遵循和音频扫描相同的层级与隐藏文件设置。"""
    if not browsing_folders():
        return []
    current = state['current_dir']
    return sorted((rel_base_of(d) for d in state['mp3_folders'] if rel_dir_of(d) == current),
                  key=natural_sort_key)


def dir_song_count(dir_rel):
    return state['mp3_folders'].get(dir_rel, 0) if dir_rel else len(state['mp3_files'])

def set_current_dir(dir_rel):
    """点开 / 返回目录：更新当前目录并刷新列表与播放器队列。"""
    state['current_dir'] = dir_rel or ''
    render_list.refresh()
    try:
        ui.run_javascript('window.__pb && window.__pb.updatePlaylist && window.__pb.updatePlaylist();')
    except Exception:
        pass

def _scan_mp3_rels(base):
    """一次遍历收集歌曲、空目录、各目录曲目数及缓存校验信息。"""
    recursive = state.get('read_subfolders', True)
    depth_limit = state.get('read_depth') or 0
    ignore_hidden = state.get('read_ignore_hidden', True)
    pending = [('', 0)] if base else []
    signatures, counts = {}, {}
    while pending:
        rel_dir, depth = pending.pop()
        counts[rel_dir] = 0
        lyrics, tracks = set(), []
        try:
            with os.scandir(os.path.join(base, rel_dir)) as entries:
                for entry in entries:
                    name = entry.name
                    if ignore_hidden and name.startswith('.'):
                        continue
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if hasattr(entry, 'is_junction') and entry.is_junction():
                                continue  # Windows 目录联接可能指回上级。
                            if recursive and (not depth_limit or depth < depth_limit):
                                pending.append((join_rel(rel_dir, name), depth + 1))
                        elif name.lower().endswith('.lrc') and entry.is_file():
                            lyrics.add(os.path.normcase(name[:-4]))
                        elif (not name.startswith(TEMP_PREFIX) and audio_tags.is_library_audio(name)
                              and entry.is_file()):
                            tracks.append((name, entry.stat()))
                    except OSError as ex:
                        log_error(f'无法读取曲库条目 {entry.path}: {ex}')
        except OSError as ex:
            log_error(f'无法扫描曲库目录 {os.path.join(base, rel_dir)}: {ex}')
        counts[rel_dir] = len(tracks)
        for name, stat in tracks:
            stem = os.path.normcase(os.path.splitext(name)[0])
            signatures[join_rel(rel_dir, name)] = (stat.st_mtime_ns, stat.st_size, stem in lyrics)

    # 父目录一定先于子目录插入，逆序累加即可免去每张文件夹卡片遍历全库。
    for rel_dir in reversed(counts):
        if rel_dir:
            counts[rel_dir_of(rel_dir)] += counts[rel_dir]
    counts.pop('', None)
    return signatures, counts


def _sort_rels(rels, mode, signatures):
    if mode == 'name':
        return sorted(rels, key=natural_sort_key)
    index = 0 if mode == 'mtime' else 1
    return sorted(rels, key=lambda r: (-signatures[r][index], natural_sort_key(r)))


def load_mp3_files(keep_current_order=False):
    path = state['folder_path']
    signatures, counts = _scan_mp3_rels(path)
    sort_mode = state.get('read_sort') or 'name'
    if keep_current_order and state['mp3_files']:
        ordered = [f for f in state['mp3_files'] if f in signatures]
        known = set(ordered)
        ordered += _sort_rels((f for f in signatures if f not in known), sort_mode, signatures)
    else:
        ordered = _sort_rels(signatures, sort_mode, signatures)
    if path != state['folder_path']:
        return  # 后台扫描期间已切换曲库，丢弃旧结果。
    previous = state['media_signatures']
    state['media_flags'] = {k: v for k, v in state['media_flags'].items()
                            if k in signatures and previous.get(k) == signatures[k]}
    state['media_signatures'] = signatures
    state['mp3_files'] = ordered
    state['mp3_folders'] = counts
    if state['current_dir'] not in counts:
        state['current_dir'] = ''
    if state['selected_file'] not in signatures:
        state['selected_file'] = None
    state['checked_files'].intersection_update(signatures)

def scan_media_flags(file_name):
    """快速检测同名 .lrc、内嵌歌词、封面；MP3 走文件头 256KB，其余格式由 audio_tags 读取。"""
    path = os.path.join(state['folder_path'], file_name)
    return audio_tags.scan_flags(path)

def get_media_flags(file_name):
    flags = state['media_flags']
    if file_name not in flags:
        flags[file_name] = scan_media_flags(file_name)
    return flags[file_name]

def clear_media_flags(file_name=None):
    if file_name:
        state['media_flags'].pop(file_name, None)
    else:
        state['media_flags'].clear()

def load_summary_text():
    n = len(state['mp3_files'])
    sub = len({rel_dir_of(f) for f in state['mp3_files'] if rel_dir_of(f)})
    total = f'全库 {n} 首' + (f'（来自 {sub} 个子文件夹）' if sub else '')
    if browsing_folders() and state.get('current_dir'):
        return f"「{state['current_dir']}」{len(visible_files())} 首 · {total}"
    return total

async def refresh_list():
    await run.io_bound(load_mp3_files, True)
    render_list.refresh()
    render_editor.refresh()
    ui.notify(f'列表已刷新：{load_summary_text()}', type='info')

def _switch_music_folder(folder):
    # 剪贴板和选中项都是相对于旧库的路径，切换根目录时必须一起失效。
    state.update(folder_path=os.path.normpath(folder), current_dir='', clip=None,
                 mp3_files=[], mp3_folders={}, selected_file=None, checked_files=set(),
                 media_flags={}, media_signatures={})
    _ctx_sync_clip()

async def select_folder():
    folder = await run.io_bound(pick_directory, state['folder_path'], '选择音乐文件夹（支持 mp3 / flac / m4a / wav / ogg 等）')
    if folder:
        _switch_music_folder(folder)
        await run.io_bound(load_mp3_files)
        ui_refs['path_label'].set_text(state['folder_path'])
        render_list.refresh()
        render_editor.refresh()
        ui.notify(f'已加载文件夹：{load_summary_text()}', type='positive')

# ================= 在线资源检索（网易云 + LRCLIB） =================
def http_get(url, timeout=6, headers=None):
    req = urllib.request.Request(url, headers={**NETEASE_HEADERS, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()

def get_json(url, timeout=6, headers=None):
    return json.loads(http_get(url, timeout=timeout, headers=headers).decode('utf-8', 'replace'))

def search_netease_songs(query, limit=8):
    url = ('https://music.163.com/api/search/get?s=' + urllib.parse.quote(query)
           + f'&type=1&limit={limit}')
    data = get_json(url)
    songs = (data.get('result') or {}).get('songs') or []
    return [{
        'id': s['id'],
        'title': s.get('name', ''),
        'artist': ' / '.join(a.get('name', '') for a in s.get('artists', [])),
        'album': (s.get('album') or {}).get('name', ''),
    } for s in songs]

def fetch_netease_lyric(song_id):
    data = get_json(f'https://music.163.com/api/song/lyric?id={song_id}&lv=1&kv=1&tv=-1')
    return ((data.get('lrc') or {}).get('lyric') or '').strip()

def fetch_netease_album_pic(song_id):
    data = get_json(f'https://music.163.com/api/song/detail?ids=[{song_id}]')
    songs = data.get('songs') or []
    if not songs:
        return None, ''
    album = songs[0].get('album') or {}
    return album.get('picUrl'), album.get('name', '')

def search_lrclib(query, limit=4):
    url = ('https://lrclib.net/api/search?q=' + urllib.parse.quote(query)
           + f'&limit={limit}')
    data = get_json(url, headers={'User-Agent': 'MusicManager/1.0'})
    return data if isinstance(data, list) else []

def build_lyric_candidates(query):
    """并发拉取多个来源的歌词候选，返回可直接预览/保存的结果列表。"""
    candidates, seen = [], set()
    try:
        songs = search_netease_songs(query, limit=8)
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            futures = {pool.submit(fetch_netease_lyric, s['id']): s for s in songs}
            for fut, s in futures.items():
                try:
                    lyric = fut.result(timeout=6)
                except Exception:
                    lyric = ''
                if lyric:
                    key = (s['title'].casefold(), s['artist'].casefold())
                    if key in seen:
                        continue
                    seen.add(key)
                    candidates.append({**s, 'lyric': lyric, 'source': '网易云'})
    except Exception:
        pass
    try:
        for item in search_lrclib(query, limit=4):
            lyric = (item.get('syncedLyrics') or item.get('plainLyrics') or '').strip()
            if not lyric:
                continue
            key = (item.get('trackName', '').casefold(), item.get('artistName', '').casefold())
            if key in seen:
                continue
            seen.add(key)
            candidates.append({
                'title': item.get('trackName', ''),
                'artist': item.get('artistName', ''),
                'album': item.get('albumName', ''),
                'lyric': lyric,
                'source': 'LRCLIB',
            })
    except Exception:
        pass
    return candidates[:10]

def build_cover_candidates(query):
    """并发拉取网易云专辑封面候选，按专辑去重。"""
    songs = search_netease_songs(query, limit=12)
    results, seen = [], set()
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        futures = {pool.submit(fetch_netease_album_pic, s['id']): s for s in songs}
        for fut, s in futures.items():
            try:
                pic_url, album_name = fut.result(timeout=6)
            except Exception:
                pic_url, album_name = None, ''
            if not pic_url:
                continue
            album = album_name or s['album']
            key = album or pic_url
            if key in seen:
                continue
            seen.add(key)
            results.append({'title': s['title'], 'artist': s['artist'],
                            'album': album, 'url': pic_url})
    return results[:8]

def fetch_thumb_data_uri(url):
    thumb_url = url + ('&' if '?' in url else '?') + 'param=180y180'
    raw = http_get(thumb_url, timeout=6)
    return 'data:image/jpeg;base64,' + base64.b64encode(raw).decode('ascii')

def query_from_tags(tags, rel_name):
    """由标签（缺失时退回文件名）生成在线搜索关键词。"""
    tags = tags or {}
    title = str(tags.get('title', '') or '').strip()
    artist = str(tags.get('artist', '') or '').strip()
    album = str(tags.get('album', '') or '').strip()
    if title:
        parts = [title]
        if artist:
            parts.append(artist.replace('/', ' '))
        elif album:
            parts.append(album)
        return ' '.join(parts)
    base = re.sub(r'^\d+[\.\-\s]+', '', os.path.splitext(rel_base_of(rel_name))[0])
    return re.sub(r'\s*[-+]\s*', ' ', base).strip()

def build_search_query(file_name):
    """优先用标签，缺失时从文件名解析 '歌名 - 歌手' / '歌名+歌手'。"""
    file_name = file_name or state['selected_file']
    if not file_name:
        return ''
    path = os.path.join(state['folder_path'], file_name)
    return query_from_tags(audio_tags.read_tags(path), file_name)

# ================= 拖拽排序与自动编号 =================
async def sync_order():
    """把浏览器里拖拽后的 DOM 顺序同步回 Python 状态。"""
    folder = state['folder_path']
    names = await ui.run_javascript('''
        Array.from(document.querySelectorAll('.song-list .song-main')).map(el => el.dataset.file)
    ''', timeout=3.0)
    if folder != state['folder_path']:
        return False
    vis = visible_files()
    if isinstance(names, list) and len(names) == len(vis) and set(names) == set(vis):
        if len(vis) == len(state['mp3_files']):
            state['mp3_files'] = names
        else:
            it = iter(names)
            vis_set = set(vis)
            state['mp3_files'] = [next(it) if f in vis_set else f for f in state['mp3_files']]
        return True
    return False

def _strip_track_number(base):
    # 只解析主文件名，否则「123.mp3」的扩展名分隔点也会被当作序号的一部分。
    stem, ext = os.path.splitext(base)
    title = re.sub(r'^\d+[.\-\s]+', '', stem)
    return title + ext if title and not title.startswith('.') else ''


def build_prefix_moves(files):
    """按当前顺序生成重命名计划：保留子文件夹与扩展名，各目录内分别从 1 编号。"""
    moves = []
    counters = {}
    for old_name in files:
        d, base = rel_dir_of(old_name), rel_base_of(old_name)
        if not audio_tags.is_library_audio(base):
            continue
        clean = _strip_track_number(base)
        if not clean:
            continue
        n = counters.get(d, 0) + 1
        counters[d] = n
        moves.append((old_name, join_rel(d, f'{n}. {clean}')))
    return moves

def _changed_order_files(before, after):
    """平铺视图中跨目录拖动时，只给目录内相对顺序变化的歌曲编号。"""
    def by_folder(files):
        grouped = {}
        for name in files:
            grouped.setdefault(rel_dir_of(name), []).append(name)
        return grouped

    old_order = by_folder(before)
    return [name for folder, names in by_folder(after).items()
            if names != old_order.get(folder) for name in names]


async def on_sort_end(e):
    """拖拽结束后同步当前视图，仅更新受影响目录的编号。"""
    folder = state['folder_path']
    current_dir = state['current_dir']
    before = visible_files()
    await asyncio.sleep(0.35)
    if folder != state['folder_path'] or current_dir != state['current_dir'] or before != visible_files():
        return
    if not await sync_order():
        render_list.refresh()
        ui.notify('排序同步失败，已恢复列表', type='warning')
        return
    if not state['auto_renumber'] or folder != state['folder_path'] or current_dir != state['current_dir']:
        return
    after = visible_files()
    if set(before) != set(after):
        return
    affected = _changed_order_files(before, after)
    if not affected:
        return
    count, failed, final_names = apply_renames(build_prefix_moves(affected))
    if failed:
        apply_rename_result(final_names, count, failed, '已自动为 {count} 首歌编号')
        return
    refresh_selected = state['selected_file'] in final_names
    _update_renamed_files(final_names)
    if refresh_selected:
        render_editor.refresh()
    # 列表已经按拖拽排好，播放器与卡片各只映射一次，避免互换文件名时又换回去。
    try:
        await ui.run_javascript(
            f'window.__pb && window.__pb.renamed({json.dumps(final_names, ensure_ascii=False)}, true);',
            timeout=1.0)
    except Exception as ex:
        log_error(f'更新排序后的歌曲列表失败：{ex}')
        render_list.refresh()

def _find_lrc(audio_path):
    """找到与音频同名的 .lrc（兼容大写扩展名）。"""
    stem = os.path.splitext(audio_path)[0]
    for ext in ('.lrc', '.LRC'):
        if os.path.isfile(stem + ext):
            return stem + ext
    return ''

def _rename_stem(rel):
    return os.path.normcase(os.path.splitext(rel)[0])


def _rename_groups(moves):
    """同名音频共用歌词，互换或连续改名的相关文件必须一起成功或回退。"""
    by_stem = {}
    for pair in moves:
        for name in pair:
            by_stem.setdefault(_rename_stem(name), []).append(pair)
    for stem in list(by_stem):
        if stem not in by_stem:
            continue
        pending = [stem]
        group = set()
        while pending:
            for pair in by_stem.pop(pending.pop(), ()):
                if pair not in group:
                    group.add(pair)
                    pending.extend(_rename_stem(name) for name in pair)
        yield group


def _rename_no_overwrite(src, dst):
    if os.path.lexists(dst):
        raise FileExistsError(f'目标已存在：{dst}')
    os.rename(src, dst)


def _rename_group(folder, group, library_stems):
    files = {}
    unpaired = set()
    moving = {old for old, _ in group}
    for old, new in sorted(group):
        if rel_dir_of(old) != rel_dir_of(new) or not _ctx_valid_name(rel_base_of(new)):
            raise ValueError(f'请使用当前目录中的有效文件名：{new}')
        src, dst = os.path.join(folder, old), os.path.join(folder, new)
        if not os.path.isfile(src):
            raise FileNotFoundError(f'歌曲已移动或删除：{old}')
        if src in files and files[src] != dst:
            raise ValueError(f'同一首歌曲有多个目标：{old}')
        files[src] = dst
        lyric = _find_lrc(src)
        target = _find_lrc(dst) or os.path.splitext(dst)[0] + '.lrc'
        if lyric:
            if lyric in files and files[lyric] != target:
                raise ValueError(f'多首歌曲共用歌词，不能拆分：{lyric}')
            if not library_stems[_rename_stem(old)].issubset(moving):
                raise ValueError(f'未改名的歌曲仍在使用歌词：{lyric}')
            if library_stems.get(_rename_stem(new), set()) - moving:
                raise ValueError(f'歌词会与未改名的歌曲同名：{target}')
            files[lyric] = target
        else:
            # 无外置歌词的歌曲也要检查目标，允许同一组内原歌词随另一首歌移走。
            unpaired.add(os.path.normcase(target))

    sources = {os.path.normcase(p) for p in files}
    targets = set()
    for path in [*files.values(), *unpaired]:
        key = os.path.normcase(path)
        if key in targets or (key not in sources and os.path.lexists(path)):
            raise FileExistsError(f'目标重名：{path}')
        targets.add(key)

    # 每一次成功移动都记录逆操作。先撤销目标名，再还原原名，互换时也不会覆盖。
    undo, staged = [], []
    try:
        for src, dst in files.items():
            temp = os.path.join(os.path.dirname(src), TEMP_PREFIX + uuid.uuid4().hex + os.path.splitext(src)[1])
            _rename_no_overwrite(src, temp)
            undo.append((temp, src))
            staged.append((temp, dst))
        for temp, dst in staged:
            _rename_no_overwrite(temp, dst)
            undo.append((dst, temp))
    except (OSError, ValueError):
        unrecovered = []
        for src, dst in reversed(undo):
            try:
                _rename_no_overwrite(src, dst)
            except OSError as ex:
                log_error(f'改名回退失败，保留原始数据 {src} -> {dst}: {ex}')
                unrecovered.append(src)
        if unrecovered:
            ui.notify(f'部分文件无法还原，请检查 {unrecovered[0]} 和错误日志', type='negative')
        raise


def apply_renames(moves):
    """按相互依赖的歌曲分组，同时处理歌词。失败的组不影响其余歌曲。"""
    folder = state['folder_path']
    library = set(state['mp3_files'])
    library_stems = {}
    for name in library:
        library_stems.setdefault(_rename_stem(name), set()).add(name)
    planned = [(old, new) for old, new in moves if old != new and old in library]
    failed, final_names = [], {}
    for group in _rename_groups(planned):
        try:
            _rename_group(folder, group, library_stems)
        except (OSError, ValueError) as ex:
            log_error(f'无法重命名 {group}: {ex}')
            failed.extend(sorted(group))
        else:
            final_names.update(group)
    return len(final_names), failed, final_names

def _update_renamed_files(final_names):
    state['checked_files'] = {final_names.get(f, f) for f in state['checked_files']}
    if state['selected_file'] in final_names:
        state['selected_file'] = final_names[state['selected_file']]
    state['mp3_files'] = [final_names.get(f, f) for f in state['mp3_files']]
    for key in ('media_flags', 'media_signatures'):
        state[key] = {final_names.get(f, f): v for f, v in state[key].items()}
    clip = state['clip']
    if clip:
        clip['paths'] = [final_names.get(f, f) for f in clip['paths']]
    update_library_scan()

def apply_rename_result(final_names, count, failed, action):
    _update_renamed_files(final_names)
    load_mp3_files(keep_current_order=True)
    render_list.refresh()
    render_editor.refresh()
    try:
        ui.run_javascript(
            f'window.__pb && window.__pb.renamed({json.dumps(final_names, ensure_ascii=False)});')
    except Exception:
        pass
    msg = action.format(count=count)
    if failed:
        msg += f'，{len(failed)} 首失败（请检查音频或歌词重名、占用及错误日志）'
    ui.notify(msg, type='positive' if not failed else 'warning')

async def add_prefix():
    folder = state['folder_path']
    synced = await sync_order()
    if folder != state['folder_path'] or not state['mp3_files']:
        return
    if not synced:
        ui.notify('未能读取当前界面顺序，已沿用上次同步的顺序', type='warning')
    count, failed, final_names = apply_renames(build_prefix_moves(state['mp3_files']))
    apply_rename_result(final_names, count, failed, '成功为 {count} 首歌添加序号')

def clear_prefix():
    if not state['mp3_files']:
        return
    moves = []
    for old_name in state['mp3_files']:
        d, base = rel_dir_of(old_name), rel_base_of(old_name)
        if not audio_tags.is_library_audio(base):
            continue
        clean_name = _strip_track_number(base)
        if not clean_name or clean_name == base:
            continue
        moves.append((old_name, join_rel(d, clean_name)))
    count, failed, final_names = apply_renames(moves)
    apply_rename_result(final_names, count, failed, '成功清除 {count} 首歌的序号')

# ================= 勾选/选中状态（纯 JS 切换，不重建列表） =================
def toggle_check(file_name, is_checked):
    if is_checked:
        state['checked_files'].add(file_name)
    else:
        state['checked_files'].discard(file_name)
    update_library_scan()

def toggle_select_all():
    vis = visible_files()
    if not vis:
        return
    vis_set = set(vis)
    checked = not vis_set.issubset(state['checked_files'])
    if checked:
        state['checked_files'].update(vis_set)
    else:
        state['checked_files'].difference_update(vis_set)
    ui.run_javascript(
        f"document.querySelectorAll('.song-list .song-check').forEach(el => el.checked = {str(checked).lower()});")
    update_library_scan()

def select_song(file_name):
    state['selected_file'] = file_name
    update_library_scan()
    ui.run_javascript(f'''
        const target = {json.dumps(file_name, ensure_ascii=False)};
        document.querySelectorAll('.song-list .song-main').forEach(el =>
            el.closest('.song-card').classList.toggle('selected-card', el.dataset.file === target));
    ''')
    render_editor.refresh()

def song_kind(file_name):
    has_lyric, has_cover = get_media_flags(file_name)
    return 'has-both' if (has_lyric and has_cover) else \
           'has-lyric' if has_lyric else 'has-cover' if has_cover else 'has-none'

def song_card_html(file_name, is_checked):
    esc = html.escape(file_name, quote=True)
    checked = ' checked' if is_checked else ''
    has_lyric, has_cover = get_media_flags(file_name)
    sub = ('有歌词' if has_lyric else '无歌词') + ' · ' + ('有封面' if has_cover else '无封面')
    name, folder = song_display(file_name)
    folder_txt = html.escape(folder + '/', quote=True) if folder else ''
    folder_style = '' if folder else ' style="display:none"'
    folder_html = f'<span class="song-folder"{folder_style} title="{html.escape(folder, quote=True)}">{folder_txt}</span>'
    return (f'<span class="drag-handle" aria-hidden="true">⋮⋮</span>'
            f'<input type="checkbox" class="song-check"{checked}>'
            f'<button type="button" class="song-play" title="播放 / 暂停"><span class="material-icons">play_arrow</span></button>'
            f'<span class="song-main" data-file="{esc}" title="{esc}"><span class="song-name">{folder_html}'
            f'<span class="song-file">{html.escape(name)}</span></span>'
            f'<span class="song-sub">{sub}</span></span>')

# ================= 图片标准化 =================
def standardize_image(img_data):
    try:
        img = Image.open(io.BytesIO(img_data))
        if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
            img = img.convert("RGBA")
            background = Image.new("RGB", img.size, (255, 255, 255))
            background.paste(img, mask=img.split()[3])
            img = background
        else:
            img = img.convert("RGB")
        width, height = img.size
        min_dim = min(width, height)
        left, top = int((width - min_dim) / 2), int((height - min_dim) / 2)
        img = img.crop((left, top, left + min_dim, top + min_dim))
        img = img.resize((800, 800), Image.Resampling.LANCZOS)
        output = io.BytesIO()
        img.save(output, format="JPEG", quality=90)
        return output.getvalue()
    except Exception:
        return img_data

# ================= 单曲编辑与封面读写 =================
def get_current_audio():
    if not state['selected_file']:
        return None, None
    file_path = os.path.join(state['folder_path'], state['selected_file'])
    return file_path, audio_tags.read_tags(file_path)

async def save_single_tags(title, artist, album, genre):
    file_path, _tags = get_current_audio()
    if not file_path:
        return
    def work():
        audio_tags.write_tags(file_path, title=title, artist=artist, album=album, genre=genre)
        clear_media_flags(rel_of_abs(file_path))
    try:
        await run.io_bound(work)
        ui.notify('标签已保存', type='positive')
        render_editor.refresh()
    except audio_tags.TagError as e:
        ui.notify(f'保存失败: {e}', type='negative')
    except Exception as e:
        ui.notify(f'保存失败: {str(e)}', type='negative')

def replace_cover(file_path, img_data):
    """替换封面：只保留一张，自动转正方形 JPEG。"""
    audio_tags.set_cover(file_path, standardize_image(img_data))
    clear_media_flags(rel_of_abs(file_path))

def rel_of_abs(file_path):
    try:
        return os.path.relpath(file_path, state['folder_path']).replace('\\', '/')
    except Exception:
        return os.path.basename(file_path)

async def handle_upload(e: events.UploadEventArguments):
    file_path, _tags = get_current_audio()
    if not file_path:
        return
    try:
        image_data = await e.file.read()
        await run.io_bound(replace_cover, file_path, image_data)
        ui.notify('封面已更新并标准化！', type='positive')
        render_list.refresh()
        render_editor.refresh()
    except audio_tags.TagError as ex:
        ui.notify(f'该格式不支持内嵌封面: {ex}', type='warning')
    except Exception as ex:
        ui.notify(f'上传失败: {str(ex)}', type='negative')

async def handle_pasted_image(e):
    if state.get('active_page', 'library') != 'library':
        return
    file_path, _tags = get_current_audio()
    if not file_path:
        ui.notify('请先选择一首歌', type='warning')
        return
    try:
        b64_str = e.args['image_data']
        _, encoded = b64_str.split(',', 1)
        raw = base64.b64decode(encoded)
        await run.io_bound(replace_cover, file_path, raw)
        ui.notify('封面已从剪贴板更新并标准化！', type='positive')
        render_list.refresh()
        render_editor.refresh()
    except audio_tags.TagError as ex:
        ui.notify(f'该格式不支持内嵌封面: {ex}', type='warning')
    except Exception as ex:
        ui.notify(f'粘贴失败: {str(ex)}', type='negative')

async def standardize_current_cover():
    def work():
        file_path, _tags = get_current_audio()
        if not file_path:
            return 'none'
        data, _mime = audio_tags.get_cover(file_path)
        if not data:
            return 'nocover'
        replace_cover(file_path, data)
        return 'ok'
    try:
        status = await run.io_bound(work)
        if status == 'none':
            return
        if status == 'nocover':
            ui.notify('当前歌曲没有封面', type='warning')
            return
        ui.notify('当前封面已标准化！', type='positive')
        render_list.refresh()
        render_editor.refresh()
    except audio_tags.TagError as e:
        ui.notify(f'该格式不支持内嵌封面: {e}', type='warning')
    except Exception as e:
        ui.notify(f'标准化失败: {e}', type='negative')

async def batch_standardize_covers():
    if not state['mp3_files']:
        return
    files = list(state['mp3_files'])
    folder = state['folder_path']
    def work():
        done, skipped, bad = 0, 0, 0
        for file_name in files:
            file_path = os.path.join(folder, file_name)
            try:
                data, _mime = audio_tags.get_cover(file_path)
                if data and audio_tags.can_cover(file_path):
                    replace_cover(file_path, data)
                    done += 1
                elif data:
                    skipped += 1
            except Exception:
                bad += 1
        return done, skipped, bad
    count, skipped, failed = await run.io_bound(work)
    msg = f'成功批量标准化 {count} 首歌的封面'
    if skipped:
        msg += f'，{skipped} 首格式不支持（已跳过）'
    if failed:
        msg += f'，{failed} 首失败'
    ui.notify(msg, type='positive' if not failed else 'warning')
    render_list.refresh()
    render_editor.refresh()

# ================= 批量补全歌词与封面 =================
def _compact_norm(s):
    s = str(s or '').casefold()
    s = re.sub(r'[\(\（\[【].*?[\)\）\]】]', '', s)
    s = re.sub(r'[\s\-_·・.,，。!?！？、\'\"“”‘’~]+', '', s)
    return s

def _candidate_score(tags, query, cand):
    t_title = _compact_norm((tags or {}).get('title', ''))
    t_artist = _compact_norm((tags or {}).get('artist', ''))
    c_title = _compact_norm(cand.get('title', ''))
    c_artist = _compact_norm(cand.get('artist', ''))
    if not c_title:
        return 0
    if t_title:
        if t_title == c_title:
            score = 60
        elif t_title in c_title or c_title in t_title:
            score = 35
        else:
            return 0
    else:
        q = _compact_norm(query)
        if not q or (c_title not in q and q not in c_title):
            return 0
        score = 30
    if t_artist:
        if t_artist == c_artist:
            score += 30
        elif c_artist and (t_artist in c_artist or c_artist in t_artist):
            score += 20
        elif c_artist:
            score -= 5
    return score

def _pick_best_candidate(tags, query, candidates):
    best, best_score = None, 0
    for cand in candidates or []:
        sc = _candidate_score(tags, query, cand)
        if sc > best_score:
            best, best_score = cand, sc
    return best if best_score >= 25 else None

def _batch_media_worker(files, folder, do_lyric, do_cover, progress, cancel_event):
    logs = progress['logs']
    for idx, rel in enumerate(files):
        if cancel_event.is_set():
            progress['cancelled'] = True
            break
        progress['current'] = rel
        path = os.path.join(folder, rel)
        try:
            has_lyric, has_cover = audio_tags.scan_flags(path)
        except Exception:
            has_lyric, has_cover = (False, False)
        need_l = do_lyric and not has_lyric
        need_c = do_cover and not has_cover
        if not need_l and not need_c:
            progress['skipped'] += 1
            logs.append(('skip', rel, '已有歌词和封面，跳过'))
            progress['done'] = idx + 1
            continue
        tags = audio_tags.read_tags(path)
        query = query_from_tags(tags, rel)
        if need_l:
            try:
                cands = [c for c in build_lyric_candidates(query) if (c.get('lyric') or '').strip()]
            except Exception:
                cands = []
            best = _pick_best_candidate(tags, query, cands)
            if best:
                try:
                    lrc_path = os.path.splitext(path)[0] + '.lrc'
                    with open(lrc_path, 'w', encoding='utf-8', newline='\n') as f:
                        f.write(best['lyric'].rstrip() + '\n')
                    progress['lyrics'] += 1
                    logs.append(('ok', rel, f"歌词已保存：{best.get('title', '')} - {best.get('artist', '')} [{best.get('source', '')}]"))
                except Exception as e:
                    progress['failed'] += 1
                    logs.append(('err', rel, f'歌词保存失败：{e}'))
            else:
                logs.append(('miss', rel, '未找到匹配的歌词'))
        if need_c:
            if not audio_tags.can_cover(path):
                logs.append(('miss', rel, '该格式不支持内嵌封面，已跳过封面'))
            else:
                try:
                    items = build_cover_candidates(query)
                except Exception:
                    items = []
                best = _pick_best_candidate(tags, query, items)
                if best:
                    try:
                        raw = http_get(best['url'], timeout=8)
                        audio_tags.set_cover(path, standardize_image(raw))
                        progress['covers'] += 1
                        logs.append(('ok', rel, f"封面已写入：{best.get('album') or best.get('title', '')}"))
                    except Exception as e:
                        progress['failed'] += 1
                        logs.append(('err', rel, f'封面写入失败：{e}'))
                else:
                    logs.append(('miss', rel, '未找到匹配的封面'))
        progress['done'] = idx + 1
    progress['finished'] = True

def open_batch_fill_dialog():
    total_all = len(state['mp3_files'])
    if not total_all:
        ui.notify('当前列表没有音乐文件', type='warning')
        return
    checked = [f for f in state['mp3_files'] if f in state['checked_files']]

    with ui.dialog() as dialog, ui.card().classes(
            'w-[680px] max-w-[94vw] surface rounded-2xl shadow-2xl p-0 overflow-hidden').props('flat'):
        with ui.row().classes('w-full items-center justify-between px-5 py-3 border-b border-gray-200'):
            ui.label('批量补全歌词与封面').classes('text-xl font-bold text-gray-800')
            ui.button(icon='close', on_click=dialog.close).props('flat round dense color=grey-7')
        with ui.column().classes('w-full p-5 gap-3'):
            if checked:
                scope_toggle = ui.toggle(
                    {'checked': f'勾选的 {len(checked)} 首', 'all': f'全部 {total_all} 首'},
                    value='checked').props('unelevated color=primary no-caps')
            else:
                scope_toggle = None
                ui.label(f'处理范围：当前列表全部 {total_all} 首').classes('text-sm text-gray-600')
            with ui.row().classes('w-full items-center gap-6'):
                do_lyric_cb = ui.checkbox('补歌词（保存同名 .lrc）', value=True).props('dense color=primary')
                do_cover_cb = ui.checkbox('补封面（内嵌到标签）', value=True).props('dense color=primary')
            ui.label('只处理缺少歌词或封面的曲目；按标签（缺失时按文件名）搜索并自动挑选最匹配的一项，找不到会自动跳过。').classes(
                'text-xs text-gray-500 leading-relaxed')
            bar = ui.linear_progress(value=0, show_value=False).classes('w-full')
            status_label = ui.label('准备就绪').classes('text-xs text-gray-600 break-all')
            with ui.scroll_area().classes('w-full h-[190px] rounded border border-gray-200 bg-gray-50 p-2'):
                log_col = ui.column().classes('w-full gap-1')
            with ui.row().classes('w-full items-center justify-end gap-2 pt-1'):
                cancel_btn = ui.button('取消', on_click=lambda: (ctx.get('cancel') or threading.Event()).set()).props(
                    'outline color=primary no-caps')
                start_btn = ui.button('开始补全').props('unelevated color=primary no-caps')
                close_btn = ui.button('关闭', on_click=dialog.close).props('flat color=grey-7 no-caps')
            cancel_btn.set_visibility(False)

            ctx = {'progress': None, 'cancel': None, 'timer': None, 'shown': 0}

            def finish_ui(progress):
                timer = ctx.get('timer')
                if timer:
                    try:
                        timer.deactivate()
                    except Exception:
                        pass
                    ctx['timer'] = None
                start_btn.set_enabled(True)
                cancel_btn.set_visibility(False)
                bar.value = 1
                cancelled = progress.get('cancelled')
                if cancelled:
                    status_label.set_text('已取消')
                else:
                    status_label.set_text(
                        f"完成：歌词 +{progress['lyrics']} · 封面 +{progress['covers']} · 跳过 {progress['skipped']} · 失败 {progress['failed']}")
                msg = f"批量补全完成：歌词 +{progress['lyrics']}，封面 +{progress['covers']}"
                if progress['skipped']:
                    msg += f"，跳过 {progress['skipped']}"
                if progress['failed']:
                    msg += f"，失败 {progress['failed']}"
                ui.notify(('已取消 · ' if cancelled else '') + msg,
                          type='warning' if (cancelled or progress['failed']) else 'positive')
                clear_media_flags()
                render_list.refresh()
                render_editor.refresh()

            def tick():
                progress = ctx.get('progress')
                if not progress:
                    return
                try:
                    bar.value = (progress['done'] / max(1, progress['total']))
                    if progress.get('finished'):
                        status_label.set_text('正在整理结果…')
                    else:
                        status_label.set_text(
                            f"正在处理 {progress['done'] + 1}/{progress['total']}：{progress.get('current', '')}")
                    logs = progress['logs']
                    while ctx['shown'] < len(logs):
                        level, rel, text = logs[ctx['shown']]
                        ctx['shown'] += 1
                        color = {'ok': 'text-green-700', 'err': 'text-red-600', 'miss': 'text-amber-700'}.get(level, 'text-gray-500')
                        with log_col:
                            ui.label(f'{rel} — {text}').classes(f'text-xs break-all {color}')
                    if progress.get('finished'):
                        finish_ui(progress)
                except Exception:
                    pass

            def start():
                if ctx.get('timer'):
                    return
                do_lyric = bool(do_lyric_cb.value)
                do_cover = bool(do_cover_cb.value)
                if not do_lyric and not do_cover:
                    ui.notify('请至少勾选一项：补歌词或补封面', type='warning')
                    return
                if scope_toggle is not None and scope_toggle.value == 'checked':
                    files = [f for f in state['mp3_files'] if f in state['checked_files']]
                else:
                    files = list(state['mp3_files'])
                if not files:
                    ui.notify('没有可处理的文件', type='warning')
                    return
                log_col.clear()
                ctx['shown'] = 0
                progress = {'total': len(files), 'done': 0, 'current': '', 'logs': [],
                            'lyrics': 0, 'covers': 0, 'skipped': 0, 'failed': 0,
                            'finished': False, 'cancelled': False}
                cancel_event = threading.Event()
                ctx['progress'] = progress
                ctx['cancel'] = cancel_event
                bar.value = 0
                start_btn.set_enabled(False)
                cancel_btn.set_visibility(True)
                status_label.set_text(f'开始处理 {len(files)} 首…')
                threading.Thread(
                    target=_batch_media_worker,
                    args=(files, state['folder_path'], do_lyric, do_cover, progress, cancel_event),
                    daemon=True).start()
                ctx['timer'] = ui.timer(0.25, tick)

            start_btn.on('click', start)
            close_btn.on('click', lambda: (ctx['cancel'] or threading.Event()).set() if (ctx.get('progress') and not ctx['progress'].get('finished')) else None)
    dialog.open()

# ================= 文件名 ↔ 标签互转 =================
FILE2TAG_PRESETS = {
    '歌手 - 歌名': '{artist} - {title}',
    '歌名 - 歌手': '{title} - {artist}',
    '序号. 歌手 - 歌名': '{index}. {artist} - {title}',
    '序号. 歌名': '{index}. {title}',
    '自定义模板…': '',
}
TAG2FILE_PRESETS = {
    '歌手 - 歌名': '{artist} - {title}',
    '序号. 歌手 - 歌名': '{index}. {artist} - {title}',
    '序号. 歌名': '{index}. {title}',
    '歌名': '{title}',
    '自定义模板…': '',
}

def _sanitize_name_part(s):
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]', ' ', str(s or ''))
    return re.sub(r'\s+', ' ', s).strip(' .')

def parse_name_template(rel, template):
    """按模板从文件名解析标签字段；不匹配返回 None。"""
    stem = os.path.splitext(rel_base_of(rel))[0]
    if '{index}' not in template:
        stem = re.sub(r'^\s*\d+[\.、\-\s]+', '', stem)
    tokens = re.split(r'(\{[a-z]+\})', template)
    pieces = []
    for tok in tokens:
        if tok == '{artist}':
            pieces.append(r'(?P<artist>.+?)')
        elif tok == '{title}':
            pieces.append(r'(?P<title>.+?)')
        elif tok == '{album}':
            pieces.append(r'(?P<album>.+?)')
        elif tok == '{index}':
            pieces.append(r'(?P<index>\d+)')
        elif tok:
            lit = tok.strip()
            if lit:
                pieces.append(re.escape(lit))
    if not pieces:
        return None
    try:
        m = re.match(r'^\s*' + r'\s*'.join(pieces) + r'\s*$', stem, flags=re.IGNORECASE)
    except re.error:
        return None
    if not m:
        return None
    out = {}
    for k in ('artist', 'title', 'album'):
        val = (m.groupdict().get(k) or '').strip()
        if val:
            out[k] = val
    return out or None

def render_name_template(template, tags, index):
    out = template
    out = out.replace('{index}', str(index))
    for k in ('artist', 'title', 'album'):
        out = out.replace('{' + k + '}', _sanitize_name_part((tags or {}).get(k, '')))
    out = re.sub(r'\s+', ' ', out).strip()
    out = re.sub(r'^[\-–—\.、]+\s*', '', out)
    out = re.sub(r'\s*[\-–—\.、]+$', '', out)
    out = re.sub(r'\s*([\-–—])\s*', r' \1 ', out)
    out = re.sub(r'\s+', ' ', out).strip(' .')
    return out[:110].strip(' .')

def build_file_to_tag_plan(files, folder, template):
    plan = []
    for rel in files:
        parsed = parse_name_template(rel, template)
        plan.append({'rel': rel, 'parsed': parsed or {}, 'skip': '' if parsed else '不符合模板'})
    return plan

def build_tag_to_file_plan(files, folder, template):
    plan, counters = [], {}
    for rel in files:
        d = rel_dir_of(rel)
        counters[d] = counters.get(d, 0) + 1
        path = os.path.join(folder, rel)
        tags = audio_tags.read_tags(path)
        name = render_name_template(template, tags, counters[d])
        ext = os.path.splitext(rel)[1]
        item = {'rel': rel, 'tags': tags, 'new_rel': '', 'skip': ''}
        if not name:
            item['skip'] = '缺少歌名 / 歌手标签'
        else:
            new_rel = join_rel(d, name + ext)
            item['new_rel'] = new_rel
            if new_rel == rel:
                item['skip'] = '名称未变'
        plan.append(item)
    return plan

def open_rename_dialog():
    total_all = len(state['mp3_files'])
    if not total_all:
        ui.notify('当前列表没有音乐文件', type='warning')
        return
    checked = [f for f in state['mp3_files'] if f in state['checked_files']]
    folder = state['folder_path']

    with ui.dialog() as dialog, ui.card().classes(
            'w-[720px] max-w-[94vw] surface rounded-2xl shadow-2xl p-0 overflow-hidden').props('flat'):
        with ui.row().classes('w-full items-center justify-between px-5 py-3 border-b border-gray-200'):
            ui.label('文件名 ↔ 标签').classes('text-xl font-bold text-gray-800')
            ui.button(icon='close', on_click=dialog.close).props('flat round dense color=grey-7')
        with ui.column().classes('w-full p-5 gap-3'):
            mode_toggle = ui.toggle({'file2tag': '文件名 → 标签', 'tag2file': '标签 → 文件名'},
                                    value='file2tag').props('unelevated color=primary no-caps')
            if checked:
                scope_toggle = ui.toggle({'checked': f'勾选的 {len(checked)} 首', 'all': f'全部 {total_all} 首'},
                                         value='checked').props('unelevated color=primary no-caps')
            else:
                scope_toggle = None
                ui.label(f'处理范围：当前列表全部 {total_all} 首').classes('text-sm text-gray-600')

            # 两个模式的面板（各自独立的模板控件）
            panels = {}
            with ui.column().classes('w-full gap-2') as p_f2t:
                ui.label('文件名模板：按模板拆出「歌手 / 歌名」，写入标签（不改文件名）。').classes('text-xs text-gray-500')
                with ui.row().classes('w-full items-center gap-2 flex-nowrap'):
                    f2t_preset = ui.select(list(FILE2TAG_PRESETS.keys()), value='歌手 - 歌名', label='预设').props('outlined dense').classes('w-44 shrink-0')
                    f2t_tpl = ui.input('模板', value=FILE2TAG_PRESETS['歌手 - 歌名']).props('outlined dense').classes('flex-1')
                ui.label('占位符：{artist} 歌手 · {title} 歌名 · {index} 序号（不写 {index} 时自动忽略开头的 "01. " 序号）').classes('text-[11px] text-gray-400')
            panels['file2tag'] = p_f2t
            with ui.column().classes('w-full gap-2') as p_t2f:
                ui.label('命名模板：用标签拼出新文件名（不写标签时自动跳过）。').classes('text-xs text-gray-500')
                with ui.row().classes('w-full items-center gap-2 flex-nowrap'):
                    t2f_preset = ui.select(list(TAG2FILE_PRESETS.keys()), value='歌手 - 歌名', label='预设').props('outlined dense').classes('w-44 shrink-0')
                    t2f_tpl = ui.input('模板', value=TAG2FILE_PRESETS['歌手 - 歌名']).props('outlined dense').classes('flex-1')
                ui.label('占位符：{artist} 歌手 · {title} 歌名 · {album} 专辑 · {index} 序号（按当前列表顺序、各目录从 1 编号）；非法字符会自动替换，.lrc 歌词跟随改名').classes('text-[11px] text-gray-400')
            panels['tag2file'] = p_t2f
            p_t2f.set_visibility(False)

            preview_head = ui.label('预览').classes('text-xs font-medium text-gray-600 mt-1')
            with ui.scroll_area().classes('w-full h-[220px] rounded border border-gray-200 bg-gray-50 p-2'):
                preview_col = ui.column().classes('w-full gap-1')

            with ui.row().classes('w-full items-center justify-end gap-2 pt-1'):
                preview_btn = ui.button('刷新预览').props('outline color=primary no-caps')
                apply_btn = ui.button('应用到所选').props('unelevated color=primary no-caps')
                ui.button('关闭', on_click=dialog.close).props('flat color=grey-7 no-caps')

            cur_plan = {'items': [], 'mode': 'file2tag'}

            def current_files():
                if scope_toggle is not None and scope_toggle.value == 'checked':
                    return [f for f in state['mp3_files'] if f in state['checked_files']]
                return list(state['mp3_files'])

            def refresh_preview():
                mode = mode_toggle.value
                cur_plan['mode'] = mode
                files = current_files()
                preview_col.clear()
                if mode == 'file2tag':
                    tpl = (f2t_tpl.value or '').strip()
                    if not tpl:
                        cur_plan['items'] = []
                        with preview_col:
                            ui.label('请先填写模板').classes('text-xs text-gray-400')
                        return
                    plan = build_file_to_tag_plan(files, folder, tpl)
                    cur_plan['items'] = plan
                    ok_n = sum(1 for it in plan if not it['skip'])
                    preview_head.set_text(f'预览：可解析 {ok_n} / {len(plan)} 首（仅预览，点击「应用到所选」才会写入标签）')
                    with preview_col:
                        for it in plan[:120]:
                            if it['skip']:
                                ui.label(f"✗ {it['rel']} — 不符合模板").classes('text-xs text-gray-400 break-all')
                            else:
                                p = it['parsed']
                                ui.label(f"✓ {rel_base_of(it['rel'])} → 歌手：{p.get('artist', '—')} ｜ 歌名：{p.get('title', '—')}").classes('text-xs text-gray-700 break-all')
                        if len(plan) > 120:
                            ui.label(f'… 还有 {len(plan) - 120} 首未列出').classes('text-xs text-gray-400')
                else:
                    tpl = (t2f_tpl.value or '').strip()
                    if not tpl:
                        cur_plan['items'] = []
                        with preview_col:
                            ui.label('请先填写模板').classes('text-xs text-gray-400')
                        return
                    plan = build_tag_to_file_plan(files, folder, tpl)
                    cur_plan['items'] = plan
                    rename_n = sum(1 for it in plan if not it['skip'])
                    preview_head.set_text(f'预览：将重命名 {rename_n} / {len(plan)} 首（同名歌词 .lrc 会一起改名）')
                    with preview_col:
                        for it in plan[:120]:
                            if it['skip']:
                                ui.label(f"· {it['rel']} — {it['skip']}").classes('text-xs text-gray-400 break-all')
                            else:
                                ui.label(f"→ {it['new_rel']}").classes('text-xs text-gray-700 break-all')
                        if len(plan) > 120:
                            ui.label(f'… 还有 {len(plan) - 120} 首未列出').classes('text-xs text-gray-400')

            def on_mode_change():
                mode = mode_toggle.value
                panels['file2tag'].set_visibility(mode == 'file2tag')
                panels['tag2file'].set_visibility(mode == 'tag2file')
                refresh_preview()

            def on_scope_change():
                refresh_preview()

            def on_f2t_preset(e):
                tpl = FILE2TAG_PRESETS.get(e.value, '')
                if tpl:
                    f2t_tpl.set_value(tpl)
                    refresh_preview()

            def on_t2f_preset(e):
                tpl = TAG2FILE_PRESETS.get(e.value, '')
                if tpl:
                    t2f_tpl.set_value(tpl)
                    refresh_preview()

            def apply():
                mode = cur_plan['mode']
                files = current_files()
                tpl = ((f2t_tpl.value if mode == 'file2tag' else t2f_tpl.value) or '').strip()
                if not tpl:
                    ui.notify('请先填写模板', type='warning')
                    return
                if mode == 'file2tag':
                    plan = build_file_to_tag_plan(files, folder, tpl)
                    ok, failed = 0, 0
                    for it in plan:
                        if it['skip']:
                            continue
                        p = os.path.join(folder, it['rel'])
                        fields = {}
                        if it['parsed'].get('title'):
                            fields['title'] = it['parsed']['title']
                        if it['parsed'].get('artist'):
                            fields['artist'] = it['parsed']['artist']
                        try:
                            audio_tags.write_tags(p, **fields)
                            ok += 1
                        except Exception:
                            failed += 1
                    dialog.close()
                    msg = f'已将 {ok} 首文件名写入标签'
                    if failed:
                        msg += f'，{failed} 首失败'
                    ui.notify(msg, type='positive' if not failed else 'warning')
                    render_editor.refresh()
                else:
                    plan = build_tag_to_file_plan(files, folder, tpl)
                    moves = [(it['rel'], it['new_rel']) for it in plan if not it['skip']]
                    if not moves:
                        ui.notify('没有需要重命名的歌曲', type='warning')
                        return
                    count, failed, final_names = apply_renames(moves)
                    dialog.close()
                    apply_rename_result(final_names, count, failed, '成功按标签重命名 {count} 首歌')

            mode_toggle.on_value_change(lambda _: on_mode_change())
            if scope_toggle is not None:
                scope_toggle.on_value_change(lambda _: on_scope_change())
            f2t_preset.on_value_change(on_f2t_preset)
            t2f_preset.on_value_change(on_t2f_preset)
            preview_btn.on('click', refresh_preview)
            apply_btn.on('click', apply)
    dialog.open()
    refresh_preview()

# ================= 在线歌词 / 封面选择弹窗 =================
async def save_lyric_file(lyric):
    file_path, _ = get_current_audio()
    if not file_path:
        return
    def work():
        lrc_path = os.path.splitext(file_path)[0] + '.lrc'
        with open(lrc_path, 'w', encoding='utf-8', newline='\n') as f:
            f.write(lyric.rstrip() + '\n')
        return lrc_path
    try:
        lrc_path = await run.io_bound(work)
        clear_media_flags(rel_of_abs(os.path.join(state['folder_path'], state['selected_file'])))
        render_list.refresh()
        ui.notify(f'歌词已保存：{os.path.basename(lrc_path)}', type='positive')
    except Exception as e:
        ui.notify(f'保存歌词失败: {e}', type='negative')

async def embed_lyric_tag(lyric):
    file_path, _tags = get_current_audio()
    if not file_path:
        return
    def work():
        audio_tags.set_lyrics(file_path, lyric)
        clear_media_flags(rel_of_abs(file_path))
    try:
        await run.io_bound(work)
        render_list.refresh()
        ui.notify('歌词已内嵌到音频标签', type='positive')
    except audio_tags.TagError as e:
        ui.notify(f'内嵌歌词失败: {e}', type='negative')
    except Exception as e:
        ui.notify(f'内嵌歌词失败: {e}', type='negative')

async def open_lyric_dialog():
    file_name = state['selected_file']
    if not file_name:
        ui.notify('请先选择一首歌', type='warning')
        return
    initial_query = build_search_query(file_name)
    with ui.dialog() as dialog, ui.card().classes('w-[820px] max-w-[95vw] surface p-6'):
        ui.label(f'在线歌词搜索 · {file_name}').classes('text-xl font-bold text-gray-800 mb-3')
        query_input = ui.input('搜索关键词', value=initial_query).classes('w-full mb-3').props('outlined dense')
        result_col = ui.column().classes('w-full gap-0 max-h-[32vh] overflow-y-auto')
        preview_col = ui.column().classes('w-full gap-2')

        def show_preview(item):
            preview_col.clear()
            with preview_col:
                ui.label(f"{item['title']} - {item['artist']}  [{item['source']}]").classes(
                    'text-sm font-bold')
                with ui.scroll_area().classes('h-[30vh] w-full border border-gray-200 rounded p-3 bg-gray-50'):
                    ui.label(item['lyric']).classes('whitespace-pre-wrap text-xs text-gray-700 font-mono')
                with ui.row().classes('w-full gap-2'):
                    ui.button('保存为 .lrc 文件', on_click=lambda: save_lyric_file(item['lyric'])).classes(
                        'flex-1').props('unelevated color=primary')
                    ui.button('内嵌到 MP3 标签', on_click=lambda: embed_lyric_tag(item['lyric'])).classes(
                        'flex-1').props('outline color=primary')

        async def do_search():
            query = query_input.value.strip() or initial_query
            result_col.clear()
            with result_col:
                ui.label('正在搜索歌词…').classes('text-sm text-gray-500 p-2')
            try:
                items = await asyncio.to_thread(build_lyric_candidates, query)
            except Exception as ex:
                result_col.clear()
                with result_col:
                    ui.label(f'搜索失败：{ex}').classes('text-sm text-red-600 p-2')
                return
            result_col.clear()
            if not items:
                with result_col:
                    ui.label('未找到匹配的歌词，请尝试修改关键词').classes('text-sm text-gray-500 p-2')
                preview_col.clear()
                return
            with result_col:
                for item in items:
                    lines = [ln.strip() for ln in item['lyric'].splitlines()
                             if ln.strip() and not ln.strip().startswith('[')]
                    teaser = ' / '.join(lines[:2])[:70] or item['album']
                    with ui.row().classes('article-row w-full items-center justify-between').on(
                            'click', lambda _, it=item: show_preview(it)):
                        with ui.column().classes('flex-1 min-w-0 gap-0'):
                            ui.label(f"{item['title']} - {item['artist']}").classes('text-sm font-medium truncate')
                            ui.label(f"[{item['source']}] {teaser}").classes('text-xs text-gray-500 truncate')
                        ui.label(item['album']).classes('text-xs text-gray-400 truncate max-w-[160px]')
            show_preview(items[0])

        with ui.row().classes('w-full justify-end gap-2 mt-3'):
            ui.button('搜索', on_click=do_search).props('unelevated color=primary')
            ui.button('关闭', on_click=dialog.close).props('flat color=grey-7')
    dialog.open()
    await do_search()

async def open_cover_dialog():
    file_name = state['selected_file']
    if not file_name:
        ui.notify('请先选择一首歌', type='warning')
        return
    initial_query = build_search_query(file_name)
    with ui.dialog() as dialog, ui.card().classes('w-[820px] max-w-[95vw] surface p-6'):
        ui.label(f'在线专辑封面搜索 · {file_name}').classes('text-xl font-bold text-gray-800 mb-3')
        query_input = ui.input('搜索关键词', value=initial_query).classes('w-full mb-3').props('outlined dense')
        result_col = ui.column().classes('w-full gap-2 max-h-[58vh] overflow-y-auto')

        async def choose_cover(item):
            try:
                raw = await asyncio.to_thread(http_get, item['url'], 8)
                file_path, _tags = get_current_audio()
                if not file_path:
                    return
                replace_cover(file_path, raw)
                dialog.close()
                render_list.refresh()
                render_editor.refresh()
                ui.notify(f'已更换封面：{item["album"] or item["title"]}', type='positive')
            except audio_tags.TagError as ex:
                ui.notify(f'该格式不支持内嵌封面: {ex}', type='warning')
            except Exception as ex:
                ui.notify(f'更换封面失败: {ex}', type='negative')

        async def do_search():
            query = query_input.value.strip() or initial_query
            result_col.clear()
            with result_col:
                ui.label('正在搜索专辑封面…').classes('text-sm text-gray-500')
            try:
                items = await asyncio.to_thread(build_cover_candidates, query)
            except Exception as ex:
                result_col.clear()
                with result_col:
                    ui.label(f'搜索失败：{ex}').classes('text-sm text-red-600')
                return
            result_col.clear()
            if not items:
                with result_col:
                    ui.label('未找到封面，请尝试修改关键词').classes('text-sm text-gray-500')
                return
            with result_col:
                with ui.grid(columns=4).classes('w-full gap-3'):
                    for item in items:
                        try:
                            data_uri = await asyncio.to_thread(fetch_thumb_data_uri, item['url'])
                        except Exception:
                            continue
                        with ui.card().classes('cursor-pointer items-center p-2').on(
                                'click', lambda _, it=item: choose_cover(it)):
                            ui.image(data_uri).classes('w-32 h-32 object-cover rounded')
                            ui.label(item['album'] or item['title']).classes('text-xs font-medium truncate w-32 text-center')
                            ui.label(item['artist']).classes('text-[11px] text-gray-500 truncate w-32 text-center')

        with ui.row().classes('w-full justify-end gap-2 mt-3'):
            ui.button('搜索', on_click=do_search).props('unelevated color=primary')
            ui.button('关闭', on_click=dialog.close).props('flat color=grey-7')
    dialog.open()
    await do_search()

# ================= 批量修改弹窗 =================
def open_batch_edit_dialog():
    if not state['checked_files']:
        ui.notify('请先在左侧勾选要修改的歌曲', type='warning')
        return
    count = len(state['checked_files'])

    with ui.dialog() as dialog, ui.card().classes('w-[600px] surface p-6'):
        ui.label(f'批量修改（{count} 首歌曲）').classes('text-xl font-bold text-gray-800 mb-3')

        with ui.row().classes('w-full gap-4'):
            with ui.column().classes('flex-1 p-4 bg-gray-50 rounded border border-gray-200'):
                ui.label('修改专辑 (Album)').classes('panel-title mb-2')
                album_input = ui.input('输入新专辑名').classes('w-full mb-4').props('outlined dense')
                def apply_album_only():
                    new_album = album_input.value.strip() if album_input.value else ''
                    if not new_album:
                        return
                    cnt = 0
                    for file_name in state['checked_files']:
                        file_path = os.path.join(state['folder_path'], file_name)
                        try:
                            audio_tags.write_tags(file_path, album=new_album)
                            cnt += 1
                        except Exception:
                            pass
                    dialog.close()
                    ui.notify(f'成功修改 {cnt} 首歌的专辑', type='positive')
                    render_editor.refresh()
                ui.button('仅修改专辑', on_click=apply_album_only).classes('w-full').props('unelevated color=primary')

            with ui.column().classes('flex-1 p-4 bg-gray-50 rounded border border-gray-200'):
                ui.label('修改风格 (Genre)').classes('panel-title mb-2')
                genre_input = ui.input('输入新风格').classes('w-full mb-4').props('outlined dense')
                def apply_genre_only():
                    new_genre = genre_input.value.strip() if genre_input.value else ''
                    if not new_genre:
                        return
                    cnt = 0
                    for file_name in state['checked_files']:
                        file_path = os.path.join(state['folder_path'], file_name)
                        try:
                            audio_tags.write_tags(file_path, genre=new_genre)
                            cnt += 1
                        except Exception:
                            pass
                    dialog.close()
                    ui.notify(f'成功修改 {cnt} 首歌的风格', type='positive')
                    render_editor.refresh()
                ui.button('仅修改风格', on_click=apply_genre_only).classes('w-full').props('unelevated color=primary')

        with ui.row().classes('w-full justify-end mt-4'):
            ui.button('关闭', on_click=dialog.close).props('flat color=grey-7')
    dialog.open()

# ================= 复制功能 =================
def copy_image_to_windows_clipboard(img_data):
    if not img_data:
        return
    opened = False
    try:
        image = Image.open(io.BytesIO(img_data))
        output = io.BytesIO()
        image.convert("RGB").save(output, "BMP")
        data = output.getvalue()[14:]
        output.close()
        win32clipboard.OpenClipboard()
        opened = True
        win32clipboard.EmptyClipboard()
        win32clipboard.SetClipboardData(win32clipboard.CF_DIB, data)
        ui.notify('封面已成功复制！去微信/QQ按 Ctrl+V 试试', type='positive')
    except Exception as e:
        ui.notify(f'复制失败: {str(e)}', type='negative')
    finally:
        if opened:
            try:
                win32clipboard.CloseClipboard()
            except Exception:
                pass

# ================= UI 区域 =================
ui.add_head_html('''
<style>
/* ===== StyleKit · Notion 风格（基座） + F 型布局（页面结构） ===== */
:root {
  /* Notion 基座色 */
  --ink: #37352f;
  --ink-strong: #1a1a2e;
  --paper: #f7f6f3;
  --page: #ffffff;
  --hover: #efedea;
  --pressed: #e3e1db;
  --hairline: #e9e7e4;
  --link-blue: #2eaadc;
  --marker-red: #eb5757;
  /* F 型布局强调色 */
  --rule: #e2e8f0;
  --vermilion: #e63946;
  --steel: #457b9d;
  --pine: #2a9d8f;
  --sand: #e9c46a;
  /* 墨色透明度 */
  --ink-70: rgba(55, 53, 47, 0.72);
  --ink-60: rgba(55, 53, 47, 0.6);
  --ink-45: rgba(55, 53, 47, 0.45);
  --accent: #e63946;
  --q-primary: #e63946;
  --font-sans: ui-sans-serif, Inter, -apple-system, 'Segoe UI', 'PingFang SC', sans-serif;
}
html.dark-ui {
  color-scheme: dark;
  --ink: #e8e5e0;
  --ink-strong: #f5f3ef;
  --paper: #191918;
  --page: #202020;
  --hover: #2a2a29;
  --pressed: #343432;
  --hairline: #33322f;
  --rule: #312f2c;
  --link-blue: #4fb8e6;
  --marker-red: #ff7a72;
  --vermilion: #ff6b6b;
  --steel: #7ea8c4;
  --pine: #4fbfae;
  --sand: #e9c46a;
  --ink-70: rgba(232, 229, 224, 0.76);
  --ink-60: rgba(232, 229, 224, 0.62);
  --ink-45: rgba(232, 229, 224, 0.45);
}

/* ---------- 画布与排版基座 ---------- */
html, body { background: var(--paper) !important; color: var(--ink); }
body { font-family: var(--font-sans) !important; font-size: 0.875rem; line-height: 1.6; -webkit-font-smoothing: antialiased; }
.nicegui-content { padding: 0 !important; gap: 0 !important; }
.q-layout, .q-page-container, .q-page { background: transparent !important; }
.font-bold, .font-extrabold, .font-black { font-weight: 600 !important; }
.flex-grow, .items-center { min-width: 0; }
::-webkit-scrollbar { width: 10px; height: 10px; }
::-webkit-scrollbar-track { background: transparent; }
::-webkit-scrollbar-thumb { background: rgba(55, 53, 47, 0.18); border-radius: 999px; border: 3px solid transparent; background-clip: content-box; }
html.dark-ui ::-webkit-scrollbar-thumb { background: rgba(232, 229, 224, 0.2); border: 3px solid transparent; background-clip: content-box; }

/* ---------- Quasar 工具类映射到规范 tokens ---------- */
.text-gray-900, .text-gray-800, .text-gray-700 { color: var(--ink) !important; }
.text-gray-600 { color: var(--ink-70) !important; }
.text-gray-500 { color: var(--ink-60) !important; }
.text-gray-400, .text-gray-300 { color: var(--ink-45) !important; }
.text-red-600, .text-negative { color: var(--marker-red) !important; }
.text-blue-800, .text-purple-800, .text-teal-6 { color: var(--ink) !important; }
.bg-gray-50, .bg-gray-100:not(body) { background: var(--hover) !important; }
.border-gray-200, .border-gray-300 { border-color: var(--hairline) !important; }
.shadow-sm, .shadow-md, .shadow-lg, .shadow-xl, .shadow-2xl { box-shadow: none !important; }
.rounded-lg, .rounded-xl, .rounded-2xl, .rounded-3xl, .rounded, .rounded-sm { border-radius: 4px !important; }
.rounded-full { border-radius: 999px !important; }
.q-separator { background: var(--hairline) !important; }

/* ---------- 表面：纸面 / 白页 / 弹层 ---------- */
.q-card, .surface {
  background: var(--page) !important;
  color: var(--ink);
  border: 1px solid var(--hairline);
  border-radius: 4px !important;
  box-shadow: none !important;
}
.q-dialog .q-card { box-shadow: 0 8px 24px rgba(15, 15, 15, 0.12) !important; }
.q-menu { background: var(--page) !important; color: var(--ink); border: 1px solid var(--hairline); border-radius: 4px !important; box-shadow: 0 8px 24px rgba(15, 15, 15, 0.12) !important; }
.q-item { color: var(--ink); font-size: 0.875rem; min-height: 32px; transition: background-color 150ms ease; }
.q-item:hover { background: var(--hover) !important; }
.q-tooltip { background: var(--ink) !important; color: var(--paper) !important; font-size: 0.75rem; border-radius: 4px !important; padding: 6px 10px; }
.q-notification { background: var(--ink) !important; color: var(--paper) !important; border-radius: 4px !important; box-shadow: 0 8px 24px rgba(15, 15, 15, 0.12) !important; font-size: 0.8125rem; }

/* ---------- 按钮：主操作墨色实心，次级幽灵按钮（仅变色，150ms） ---------- */
.q-btn {
  border-radius: 4px !important;
  font-family: var(--font-sans) !important;
  text-transform: none !important;
  letter-spacing: 0;
  font-weight: 500;
  box-shadow: none !important;
  transition: background-color 150ms ease, color 150ms ease, border-color 150ms ease;
}
.q-btn:before { box-shadow: none !important; }
.q-btn.bg-primary, .q-btn.bg-blue-6, .q-btn.bg-purple-6, .q-btn.bg-teal-6, .q-btn.bg-green-6, .q-btn.bg-red-5, .q-btn.bg-indigo-6 {
  background: var(--ink) !important;
  color: var(--paper) !important;
}
.q-btn.bg-primary:hover { background: color-mix(in srgb, var(--ink) 86%, var(--paper)) !important; }
.q-btn.bg-primary:active { background: var(--ink-strong) !important; }
.q-btn.text-primary { color: var(--ink) !important; }
.q-btn.text-grey-7, .q-btn.text-grey-8, .q-btn.text-grey-5 { color: var(--ink-60) !important; }
.q-btn.text-white { color: var(--paper) !important; }
.q-btn--outline { color: var(--ink) !important; }
.q-btn--outline:before { border: 1px solid var(--hairline) !important; }
.q-btn--outline:hover:before { border-color: var(--ink-45) !important; }
.q-btn--flat:hover { background: var(--hover) !important; }
.q-btn--flat:active { background: var(--pressed) !important; }
.q-btn--round { border-radius: 4px !important; }
.q-btn.disabled, .q-btn[disabled] { opacity: 0.4 !important; }
/* Quasar 复选框勾选态：底色是 --q-primary（即 --ink），勾默认写死白色，深色主题下白勾压浅底看不清；
   改成 --paper，与列表里的 .song-check（墨色底 + 纸色勾）一致 */
.q-checkbox__svg { color: var(--paper) !important; }

/* 分段切换（模式 / 搜索类型 / 来源） */
.q-btn-toggle { background: transparent !important; border: 1px solid var(--hairline); border-radius: 4px; box-shadow: none !important; overflow: hidden; }
.q-btn-group { box-shadow: none !important; }
.q-btn-toggle .q-btn { color: var(--ink-60) !important; background: transparent !important; min-height: 28px; font-size: 0.8125rem; }
.q-btn-toggle .q-btn[aria-pressed="true"], .q-btn-toggle .q-btn.bg-primary { background: var(--hover) !important; color: var(--ink) !important; font-weight: 600; box-shadow: none !important; }
.q-btn-toggle .q-btn[aria-pressed="true"]:hover, .q-btn-toggle .q-btn.bg-primary:hover { background: var(--hover) !important; }

/* ---------- 输入控件：4px 圆角 + hairline，焦点转墨色 ---------- */
.q-field--outlined .q-field__control { border-radius: 4px !important; background: var(--page) !important; }
.q-field--outlined .q-field__control:before { border: 1px solid var(--hairline) !important; }
.q-field--outlined .q-field__control:hover:before { border-color: var(--ink-45) !important; }
.q-field--outlined.q-field--highlighted .q-field__control:before { border-color: transparent !important; }
.q-field--outlined.q-field--highlighted .q-field__control:after { border: 1px solid var(--ink) !important; border-radius: 4px; }
.q-field__label { color: var(--ink-60) !important; }
.q-field--outlined.q-field--dense.q-field--float .q-field__label { top: 4px !important; transform: translateY(-50%) scale(0.75) !important; }
.detail-card .q-field--outlined.q-field--dense.q-field--float .q-field__label { top: 0 !important; }
.q-field--highlighted .q-field__label { color: var(--ink) !important; }
.q-field__native, .q-field__input, .q-field__prefix, .q-field__suffix, .q-field__input--padding { color: var(--ink) !important; }
.q-field__native::placeholder, .q-field__input::placeholder { color: var(--ink-60) !important; opacity: 1; }
.q-field__bottom { color: var(--ink-45); font-size: 0.6875rem; }
.q-field__focusable-action { color: var(--ink-60) !important; }
.q-menu .q-item--active { color: var(--ink) !important; background: var(--hover) !important; font-weight: 600; }
.q-toggle__inner--truthy { color: var(--ink) !important; }

/* ---------- 检查器内联输入（Notion Inline Input：只留 1px 底线） ---------- */
.detail-card .q-field--outlined .q-field__control { background: transparent !important; border-radius: 0 !important; min-height: 36px; }
.detail-card .q-field--outlined .q-field__control:before { border: none !important; border-bottom: 1px solid var(--hairline) !important; border-radius: 0 !important; }
.detail-card .q-field--outlined .q-field__control:hover:before { border-bottom-color: var(--ink-45) !important; }
.detail-card .q-field--outlined.q-field--highlighted .q-field__control:before { border-bottom-color: transparent !important; }
.detail-card .q-field--outlined.q-field--highlighted .q-field__control:after { border: none !important; border-bottom: 1px solid var(--ink) !important; border-radius: 0 !important; }
.detail-card .q-field--outlined .q-field__native { padding-left: 0; }
.detail-card .q-field__label { left: 0 !important; }

/* ===== F 型布局：紧凑页头（左标题 + 右统计同行）→ 1px 横线 → 竖笔（文章列表） ===== */
.scan-header { display: flex; flex-direction: column; align-items: stretch; width: 100%; padding: 8px 0 0; }
.scan-head-row { display: flex; align-items: flex-start; justify-content: space-between; gap: 10px 40px; width: 100%; flex-wrap: wrap; }
.scan-head-main { flex: 0 0 auto; min-width: 180px; max-width: 360px; display: flex; flex-direction: column; align-items: flex-start; padding-top: 10px; }
.scan-head-main.scan-head-solo { flex: 1 1 auto; min-width: 0; max-width: 760px; padding-top: 0; }
.scan-title { font-size: 1.375rem; line-height: 1.3; font-weight: 700; letter-spacing: -0.015em; color: var(--ink-strong); margin: 0; }
.scan-lead { font-size: 0.8125rem; line-height: 1.6; color: var(--ink-60); margin: 6px 0 0; max-width: 100%; }
.scan-head-main.scan-head-solo .scan-lead { font-size: 0.875rem; line-height: 1.7; color: var(--ink-70); max-width: 68ch; margin-top: 8px; }
.scan-rule { width: 100%; height: 1px; background: var(--rule); margin-top: 6px; flex: none; }
.scan-row { display: flex; align-items: flex-start; gap: 32px; width: 100%; max-width: 900px; padding: 8px 0 4px; flex: none; }
.scan-row.scan-row-inline { flex: 1 1 480px; width: auto; max-width: none; gap: 12px 24px; padding: 0; }
.scan-item { flex: 1 1 0; min-width: 0; display: flex; flex-direction: column; gap: 2px; text-align: left; }
/* 同行统计项不摊开整行：按内容宽度靠左紧凑排列 */
.scan-row-inline .scan-item { position: relative; flex: 0 0 auto; }
.scan-label { font-size: 0.8125rem; font-weight: 600; letter-spacing: 0.06em; text-transform: uppercase; line-height: 1.4; color: var(--steel); }
html.dark-ui .scan-label { color: var(--ink-45); }
.scan-item-title { font-size: 1.25rem; font-weight: 600; line-height: 1.35; color: var(--ink-strong); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; max-width: 100%; }
.scan-row-inline .scan-item-title { font-size: 1.125rem; line-height: 1.4; }
.scan-item-sub { font-size: 0.875rem; line-height: 1.5; color: var(--ink-60); display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
/* 同行统计项：说明默认收起，只在鼠标悬浮该项标题时以浮层显示（不占布局、不引起跳动） */
.scan-row-inline .scan-item-sub { position: absolute; top: calc(100% + 6px); left: 0; z-index: 40; display: block; width: max-content; max-width: 260px; padding: 6px 10px; border-radius: 6px; background: var(--paper); border: 1px solid var(--hairline); box-shadow: 0 8px 22px rgba(0, 0, 0, 0.22); color: var(--ink-70); font-size: 0.75rem; line-height: 1.55; white-space: normal; -webkit-line-clamp: unset; overflow: visible; opacity: 0; visibility: hidden; transform: translateY(-2px); transition: opacity 120ms ease, transform 120ms ease, visibility 120ms; pointer-events: none; }
.scan-row-inline .scan-item:last-child .scan-item-sub { left: auto; right: 0; }
.scan-row-inline .scan-item-title:hover + .scan-item-sub { opacity: 1; visibility: visible; transform: translateY(0); }
.scan-item.clickable { cursor: pointer; border-bottom: 2px solid transparent; padding-bottom: 6px; transition: border-color 150ms ease; }
.scan-item.clickable:hover .scan-item-title { color: var(--ink); }
.scan-item.clickable:focus-visible { outline: 2px solid var(--link-blue); outline-offset: 4px; }
.scan-item.active { border-bottom-color: var(--accent); }
.scan-item.active .scan-item-title { color: var(--accent); }
.scan-item.active .scan-label { color: var(--ink-45); }
.sk-mark { background: color-mix(in srgb, var(--sand) 35%, transparent); padding: 0 2px; border-radius: 0; font-weight: 400; }

/* 文章列表（竖笔）：2px×48px 竖条 / 1px 分隔 / hover 竖条 4px 且底色转白 */
.article-list { display: flex; flex-direction: column; width: 100%; }
.article-row { position: relative; display: flex; align-items: center; gap: 12px; width: 100%; background: transparent; border: 0; border-bottom: 1px solid var(--rule); border-radius: 0 !important; padding: 12px 16px 12px 20px; text-align: left; transition: background-color 150ms ease; cursor: pointer; }
.article-row::before { content: ''; position: absolute; left: 0; top: calc(50% - 24px); width: 2px; height: 48px; background: var(--accent); transition: width 150ms ease; }
.article-row:hover { background: var(--page); }
.article-row:hover::before { width: 4px; }
.article-row.selected, .article-row.is-active { background: var(--page); }
.article-row.selected::before, .article-row.is-active::before { width: 4px; }
.article-row:focus-visible { outline: 2px solid var(--link-blue); outline-offset: -2px; }

/* 搜索结果行（沿用文章列表语言，竖条三色轮换：朱 / 钢蓝 / 松绿） */
.result-row { position: relative; display: flex; align-items: center; gap: 12px; width: 100%; background: transparent; border: 0; border-bottom: 1px solid var(--rule); border-radius: 0 !important; padding: 12px 16px 12px 20px; cursor: pointer; transition: background-color 150ms ease; }
.result-row::before { content: ''; position: absolute; left: 0; top: calc(50% - 24px); width: 2px; height: 48px; background: var(--accent); transition: width 150ms ease; }
.result-row:nth-child(3n+2)::before { background: var(--steel); }
.result-row:nth-child(3n)::before { background: var(--pine); }
.result-row:hover { background: var(--page); }
.result-row:hover::before { width: 4px; }
.result-row.selected { background: var(--page); }
.result-row.selected::before { width: 4px; }

/* Callout 提示块 */
.callout { display: flex; align-items: flex-start; gap: 8px; background: var(--hover); border-radius: 4px; padding: 12px 16px; font-size: 0.875rem; line-height: 1.6; color: var(--ink); }
.callout .q-icon { font-size: 16px; color: var(--ink-60); margin-top: 2px; flex: none; }
.ic-ok { color: var(--pine) !important; }
.ic-err { color: var(--marker-red) !important; }
.queue-row { padding: 6px 4px; border-bottom: 1px solid var(--rule); transition: background-color 150ms ease; }
.queue-row:hover { background: var(--hover); }
.queue-row:last-child { border-bottom: 0; }
/* 工具箱页：整页纵向滚动，子面板保持自然高度（不被 flex 压缩、不重叠） */
.tb-page { overflow-y: auto !important; overflow-x: hidden !important; scrollbar-gutter: stable; }
.tb-page > * { flex-shrink: 0 !important; }

/* ===== 顶部导航（Ghost 按钮 + hairline 底线） ===== */
.nav-bar { background: var(--paper) !important; border-bottom: 1px solid var(--hairline) !important; box-shadow: none !important; }
.brand-title { font-size: 0.875rem; font-weight: 600; color: var(--ink); letter-spacing: -0.01em; }
.brand-logo { width: 22px; height: 22px; display: block; flex: none; margin-right: 6px; border-radius: 50%; }
.nav-tab { padding: 6px 10px; border-radius: 4px; cursor: pointer; font-size: 0.875rem; color: var(--ink-60);
  display: flex; align-items: center; gap: 6px; user-select: none; white-space: nowrap;
  transition: background-color 150ms ease, color 150ms ease; }
.nav-tab .q-icon { font-size: 16px; color: var(--ink-60); }
.nav-tab:hover { background: var(--hover); color: var(--ink); }
.nav-tab:hover .q-icon { color: var(--ink); }
.nav-tab.active { background: var(--hover); color: var(--ink) !important; font-weight: 600; box-shadow: none; }
.nav-tab.active .q-icon { color: var(--ink) !important; }
.app-main { padding: 0 24px 12px; }

/* ===== 音乐库：侧栏（Notion 侧边栏）+ 曲目列表（F 文章列表）+ 检查器 ===== */
.panel-title { font-size: 1rem; font-weight: 600; color: var(--ink); letter-spacing: -0.01em; line-height: 1.3; }
.sidebar-card { padding: 16px; flex-wrap: nowrap !important; }
.sidebar-card .q-btn { padding-left: 8px; padding-right: 8px; min-height: 32px; }
.sidebar-card .q-btn--flat .q-btn__content, .sidebar-card .q-btn--outline .q-btn__content { justify-content: flex-start; }
.sidebar-check { display: flex; align-items: center; width: 100%; min-height: 32px; padding: 0 8px !important; box-sizing: border-box;
  border: 1px solid var(--hairline); border-radius: 4px; transition: border-color 150ms ease, background-color 150ms ease; }
.sidebar-check:hover { border-color: var(--ink-45); background: var(--hover); }
.sidebar-label { font-size: 0.75rem; font-weight: 600; letter-spacing: 0.06em; text-transform: uppercase; color: var(--ink-45); }
.q-card.list-panel { background: transparent !important; border: 0 !important; box-shadow: none !important; padding: 2px 0 0 12px; }
.song-list.article-list { gap: 0 !important; }
.song-card { position: relative; display: flex; align-items: center; gap: 8px; min-height: 48px; padding: 6px 14px 6px 8px; background: transparent; border: 0; border-bottom: 1px solid var(--rule); border-radius: 0 !important; cursor: pointer; transition: background-color 150ms ease; }
.song-card::before { content: ''; position: absolute; left: 0; top: calc(50% - 13px); width: 2px; height: 26px; background: var(--hairline); transition: width 150ms ease; }
.song-card:hover { background: var(--page); }
.song-card:hover::before { width: 4px; }
.song-card.selected-card { background: var(--page) !important; border: 0 !important; border-bottom: 1px solid var(--rule) !important; }
.song-card.selected-card::before { width: 4px; }
.song-card.has-both::before { background: var(--accent); }
.song-card.has-lyric::before { background: var(--steel); }
.song-card.has-cover::before { background: var(--pine); }
.song-card.has-none::before { background: var(--hairline); }
.song-card > input, .song-card > .song-main, .song-card > .drag-handle, .song-card > .song-play { position: relative; z-index: 1; }
.drag-handle { width: 16px; flex: none; font-size: 0.75rem; line-height: 1; color: var(--ink-45); opacity: 0; transition: opacity 150ms ease; user-select: none; text-align: center; letter-spacing: -2px; }
.song-card:hover .drag-handle, .song-card.selected-card .drag-handle, .song-card:focus-within .drag-handle { opacity: 1; }
.song-check { appearance: none; -webkit-appearance: none; width: 16px; height: 16px; margin: 0; flex: none; border: 1px solid var(--ink-45); border-radius: 4px; background: transparent; cursor: pointer; position: relative; transition: background-color 150ms ease, border-color 150ms ease; }
.song-check:hover { background: var(--hover); }
.song-check:checked { background: var(--ink); border-color: var(--ink); }
.song-check:checked::after { content: ''; position: absolute; left: 4px; top: 1px; width: 5px; height: 9px; border: solid var(--paper); border-width: 0 2px 2px 0; transform: rotate(45deg); }
.song-check:focus-visible { outline: 2px solid var(--link-blue); outline-offset: 2px; }
.song-main { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 1px; }
.song-name { font-size: 0.875rem; font-weight: 600; line-height: 1.35; color: var(--ink); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.song-folder { color: var(--ink-60); font-weight: 500; margin-right: 1px; }
.folder-bar { background: var(--page); border-bottom: 1px solid var(--rule); color: var(--ink-60); }
.folder-bar .q-btn { min-height: 24px; padding: 2px 6px; font-size: 0.875rem !important; }
.view-toggle { gap: 2px !important; }
.view-toggle .q-btn { min-height: 26px; padding: 2px 8px !important; font-size: 0.8125rem !important; }
.folder-section { gap: 0 !important; }
.folder-list { gap: 0 !important; }
.folder-card { display: flex; align-items: center; gap: 10px; min-height: 36px; margin: 0 !important; padding: 4px 14px 4px 10px; border-bottom: 1px solid var(--rule); cursor: pointer; color: var(--ink); transition: background-color 150ms ease; }
.folder-card:hover { background: var(--page); }
.folder-card > .q-icon:first-child { color: var(--accent); font-size: 18px; }
.folder-card > .q-icon:last-child { font-size: 16px; }
.folder-card .text-sm { font-size: 0.9375rem; font-weight: 500; line-height: 1.4; }
.folder-card .text-xs { font-size: 0.8125rem; line-height: 1.4; }
.folder-card > .q-icon:last-child, .folder-card > .text-xs { color: var(--ink-60); }
.folder-music-gap { height: 0; border-bottom: 1px solid var(--rule); }
.song-sub { font-size: 0.75rem; line-height: 1.4; color: var(--ink-60); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.song-list.compact-list .song-card { min-height: 34px; padding-top: 4px; padding-bottom: 4px; }
.song-list.compact-list .song-card::before { height: 18px; top: calc(50% - 9px); }
.song-list.compact-list .song-sub { display: none; }
.song-list.compact-list .song-name { font-size: 0.8125rem; font-weight: 500; }
.song-list.compact-list .song-check { width: 14px; height: 14px; }
.song-list.compact-list .song-check:checked::after { left: 3px; top: 0; width: 4px; height: 8px; }
.legend-bar { display: inline-block; width: 2px; height: 14px; border-radius: 0; vertical-align: -2px; margin-right: 4px; }
.legend-bar.lb-both { background: var(--accent); }
.legend-bar.lb-lyric { background: var(--steel); }
.legend-bar.lb-cover { background: var(--pine); }
.legend-bar.lb-none { background: var(--hairline); }
.nicegui-splitter .q-splitter__separator { background: transparent; transition: background-color 150ms ease; }
.nicegui-splitter .q-splitter__separator:hover { background: var(--hairline) !important; }
.nicegui-splitter .q-splitter__panel { min-width: 0; }
.sortable-ghost { opacity: 0.4 !important; background: var(--hover) !important; border: 1px dashed var(--ink-45) !important; }
.sortable-drag { opacity: 0.95 !important; background: var(--page) !important; box-shadow: 0 8px 24px rgba(15, 15, 15, 0.12) !important; }
.no-select { user-select: none; -webkit-user-select: none; }
.detail-card { padding: 20px; }
.detail-card > * { flex-shrink: 0 !important; }
.cover-preview { border: 1px solid var(--hairline); }
.cover-placeholder { border: 1px dashed var(--hairline) !important; background: var(--hover) !important; color: var(--ink-45) !important; }

/* ===== 设置弹窗 ===== */
.settings-nav { background: transparent !important; border-right: 1px solid var(--hairline); }
.settings-nav-item { width: 100%; padding: 6px 10px; border-radius: 4px; cursor: pointer; font-size: 0.875rem;
  color: var(--ink-60); display: flex; align-items: center; gap: 8px; box-sizing: border-box; transition: background-color 150ms ease, color 150ms ease; }
.settings-nav-item .q-icon { font-size: 16px; }
.settings-nav-item:hover { background: var(--hover); color: var(--ink); }
.settings-nav-item.active { background: var(--hover); color: var(--ink); font-weight: 600; }
.settings-section-title { font-size: 0.75rem; font-weight: 600; color: var(--ink-45); letter-spacing: 0.06em; text-transform: uppercase; line-height: 1.4; }
.setting-desc { font-size: 0.75rem; color: var(--ink-60); line-height: 1.6; }
/* ===== 调色盘：预览舞台 + 配色卡片 + 自选颜色 ===== */
.palette-stage { display: flex; align-items: center; gap: 14px; padding: 12px 14px; border: 1px solid var(--hairline);
  border-radius: 6px; background: var(--page); width: 100%; box-sizing: border-box; }
.ps-window { width: 176px; height: 100px; flex: none; border-radius: 6px; background: var(--paper); border: 1px solid var(--hairline);
  padding: 8px; box-sizing: border-box; display: flex; flex-direction: column; gap: 6px; overflow: hidden; }
.ps-bar { height: 15px; flex: none; border-radius: 3px; background: var(--page); border: 1px solid var(--hairline);
  display: flex; align-items: center; gap: 5px; padding: 0 5px; box-sizing: border-box; }
.ps-bar .ps-dot { width: 6px; height: 6px; border-radius: 50%; background: var(--accent); flex: none; }
.ps-bar i { display: block; height: 3px; border-radius: 2px; background: var(--ink-45); }
.ps-bar i:nth-child(2) { width: 34px; }
.ps-bar i:nth-child(3) { width: 16px; margin-left: auto; }
.ps-body { flex: 1; display: flex; gap: 6px; min-height: 0; }
.ps-side { width: 36px; flex: none; border-radius: 3px; background: var(--page); border: 1px solid var(--hairline);
  padding: 6px 5px; box-sizing: border-box; display: flex; flex-direction: column; gap: 5px; }
.ps-side i { display: block; height: 3px; border-radius: 2px; background: var(--ink-45); }
.ps-side i:first-child { background: var(--accent); width: 78%; }
.ps-main { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 5px; }
.ps-cover { flex: 1; border-radius: 3px; background: var(--page); border: 1px solid var(--hairline); position: relative; overflow: hidden; }
.ps-cover::before { content: ''; position: absolute; left: 7px; bottom: 7px; width: 26px; height: 5px; border-radius: 2px; background: var(--ink); opacity: .78; }
.ps-cover::after { content: ''; position: absolute; right: 7px; top: 7px; width: 14px; height: 14px; border-radius: 50%; background: var(--accent); opacity: .92; }
.ps-meta { display: flex; flex-direction: column; gap: 4px; }
.ps-meta i { display: block; height: 3px; border-radius: 2px; background: var(--ink-45); }
.ps-meta i:last-child { width: 56%; }
.palette-caption { display: flex; flex-direction: column; gap: 4px; min-width: 0; }
.palette-caption b { font-size: 0.875rem; font-weight: 600; color: var(--ink); line-height: 1.4; }
.palette-caption b span { font-weight: 600; color: var(--accent); }

.palette-group { width: 100%; display: flex; flex-direction: column; gap: 8px; }
.palette-group-head { display: flex; align-items: baseline; gap: 8px; flex-wrap: wrap; }
.palette-group-name { font-size: 0.8125rem; font-weight: 600; color: var(--ink); }
.palette-group-desc { font-size: 0.75rem; color: var(--ink-60); }
.palette-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 10px; width: 100%; }
.palette-grid.palette-grid-5 { grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 8px; }
.palette-card { border: 1px solid var(--hairline); border-radius: 6px; padding: 6px; cursor: pointer; background: var(--page);
  display: flex; flex-direction: column; gap: 6px; box-sizing: border-box; user-select: none; -webkit-user-select: none;
  transition: border-color 150ms ease, box-shadow 150ms ease, background-color 150ms ease; }
.palette-card:hover { border-color: var(--ink-45); background: var(--hover); }
.palette-card.active { border-color: var(--accent); box-shadow: 0 0 0 1px var(--accent); }
.palette-card.active:hover { border-color: var(--accent); }
.palette-thumb { height: 56px; border-radius: 4px; overflow: hidden; position: relative; display: flex; flex-direction: column;
  padding: 7px; gap: 5px; box-sizing: border-box; border: 1px solid transparent; }
.palette-thumb .pt-top { display: flex; align-items: center; gap: 4px; }
.palette-thumb .pt-dot { width: 8px; height: 8px; border-radius: 50%; flex: none; }
.palette-thumb .pt-bar { height: 4px; border-radius: 2px; flex: 1; }
.palette-thumb .pt-row { display: flex; gap: 5px; flex: 1; align-items: stretch; min-height: 0; }
.palette-thumb .pt-card { flex: 1; border-radius: 3px; }
.palette-thumb .pt-lines { flex: 1; display: flex; flex-direction: column; gap: 4px; justify-content: center; min-width: 0; }
.palette-thumb .pt-lines i { display: block; height: 3px; border-radius: 2px; }
.palette-thumb .pt-swatches { display: grid; grid-template-columns: 1fr 1fr; grid-template-rows: 1fr 1fr; gap: 2px; height: 100%; }
.palette-thumb .pt-swatches span { display: block; border-radius: 2px; }
.palette-name { font-size: 0.75rem; font-weight: 500; color: var(--ink); text-align: center; line-height: 1.3;
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.palette-card.active .palette-name { font-weight: 600; }

.custom-panel { width: 100%; box-sizing: border-box; border: 1px solid var(--hairline); border-radius: 6px; padding: 12px 14px;
  background: var(--page); display: flex; flex-direction: column; gap: 10px; }
.custom-color-input { width: 44px; height: 30px; padding: 0; border: 1px solid var(--hairline); border-radius: 4px;
  background: transparent; cursor: pointer; }
.custom-color-input::-webkit-color-swatch-wrapper { padding: 2px; }
.custom-color-input::-webkit-color-swatch { border: 0; border-radius: 2px; }
.custom-mode-group { display: inline-flex; border: 1px solid var(--hairline); border-radius: 4px; overflow: hidden; }
.custom-mode-btn { border: 0; background: transparent; color: var(--ink-60); font: inherit; font-size: 0.75rem;
  padding: 5px 14px; cursor: pointer; transition: background-color 150ms ease, color 150ms ease; }
.custom-mode-btn + .custom-mode-btn { border-left: 1px solid var(--hairline); }
.custom-mode-btn:hover { background: var(--hover); color: var(--ink); }
.custom-mode-btn.active { background: var(--hover); color: var(--ink); font-weight: 600; }
.custom-hex { font-family: ui-monospace, Consolas, monospace; font-size: 0.75rem; color: var(--ink-60); }

/* ---------- 本地播放：卡片播放键 + 底部迷你播放条 ---------- */
.song-play { flex: none; width: 22px; height: 22px; border: 0; border-radius: 4px; background: transparent; color: var(--ink-45);
  display: inline-flex; align-items: center; justify-content: center; cursor: pointer; padding: 0; opacity: 0;
  transition: opacity 150ms ease, background-color 150ms ease, color 150ms ease; position: relative; z-index: 1; }
.song-play .material-icons { font-size: 18px; line-height: 1; }
.song-card:hover .song-play, .song-card.selected-card .song-play, .song-card.playing-card .song-play,
.song-card:focus-within .song-play { opacity: 1; }
.song-play:hover { background: var(--hover); color: var(--ink); }
.song-card.playing-card .song-play { color: var(--accent); }
.song-card.playing-card .song-play .material-icons { font-size: 18px; }
.song-card.playing-card { background: var(--page) !important; }
.song-card.playing-card::before { width: 4px; background: var(--accent); }
.song-list.compact-list .song-play { width: 18px; height: 18px; }
.song-list.compact-list .song-play .material-icons { font-size: 15px; }

.player-bar { display: flex; align-items: center; gap: 10px; width: 100%; min-height: 58px; padding: 6px 16px;
  background: var(--paper); border-top: 1px solid var(--rule); flex: none; box-sizing: border-box;
  position: relative; z-index: 6000; }
.pb-info { display: flex; align-items: center; gap: 10px; min-width: 0; flex: 0 1 250px; }
.pb-icon { width: 36px; height: 36px; flex: none; border-radius: 6px; background: var(--hover); color: var(--ink);
  display: flex; align-items: center; justify-content: center; overflow: hidden; }
.pb-icon .material-icons { font-size: 20px; }
.pb-meta { min-width: 0; display: flex; flex-direction: column; gap: 1px; }
.pb-title { font-size: 0.8125rem; font-weight: 500; color: var(--ink-strong); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.pb-sub { font-size: 0.6875rem; color: var(--ink-60); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.pb-btn { flex: none; width: 30px; height: 30px; border: 0; border-radius: 4px; background: transparent; color: var(--ink-60);
  display: inline-flex; align-items: center; justify-content: center; cursor: pointer; padding: 0;
  transition: background-color 150ms ease, color 150ms ease; }
.pb-btn:hover { background: var(--hover); color: var(--ink); }
.pb-btn .material-icons { font-size: 20px; line-height: 1; }
.pb-btn.pb-main { width: 34px; height: 34px; background: var(--ink); color: var(--paper); border-radius: 6px; }
.pb-btn.pb-main:hover { background: var(--ink-strong); color: var(--paper); }
.pb-btn.pb-main .material-icons { font-size: 22px; }
.pb-progress { flex: 1 1 auto; min-width: 120px; display: flex; align-items: center; gap: 8px; }
.pb-time { flex: none; width: 36px; text-align: center; font-size: 0.6875rem; color: var(--ink-60); font-variant-numeric: tabular-nums; }
/* 滑块：视觉轨道 4px，但整个 input 高 22px 作为可点击/拖动热区（原来只有 4px，音量条几乎点不中） */
.pb-range { -webkit-appearance: none; appearance: none; flex: 1; min-width: 40px; height: 22px; cursor: pointer;
  background: transparent; outline: none; margin: 0; padding: 0; touch-action: none; }
.pb-range::-webkit-slider-runnable-track { height: 4px; border-radius: 2px;
  background: linear-gradient(to right, var(--ink) 0%, var(--ink) var(--pb-fill, 0%), var(--hairline) var(--pb-fill, 0%), var(--hairline) 100%); }
.pb-range::-webkit-slider-thumb { -webkit-appearance: none; appearance: none; width: 12px; height: 12px; margin-top: -4px;
  border-radius: 50%; background: var(--ink); border: 2px solid var(--paper); box-shadow: 0 0 0 1px var(--ink-45); }
.pb-range::-moz-range-track { height: 4px; border-radius: 2px; background: var(--hairline); }
.pb-range::-moz-range-progress { height: 4px; border-radius: 2px; background: var(--ink); }
.pb-range::-moz-range-thumb { width: 8px; height: 8px; border-radius: 50%; background: var(--ink); border: 2px solid var(--paper); }
.pb-vol { display: flex; align-items: center; gap: 4px; flex: 0 0 auto; }
.pb-vol-range { width: 96px; flex: none; }
.pb-mode.pb-muted { display: none; }
#localAudio { display: none; }
@media (max-width: 900px) { .pb-info { flex-basis: 150px; } .pb-vol-range { width: 64px; } }

/* ---------- 工具箱：工具切换器（Block Row 语言）与波形 ---------- */
.tb-tool { display: inline-flex; align-items: center; gap: 6px; padding: 6px 10px; border-radius: 4px; font-size: 0.8125rem; font-weight: 500;
  color: var(--ink-60); cursor: pointer; white-space: nowrap; user-select: none; background: transparent;
  transition: background-color 150ms ease, color 150ms ease; }
.tb-tool .q-icon { font-size: 16px; }
.tb-tool:hover { background: var(--hover); color: var(--ink); }
.tb-tool.active { background: var(--hover); color: var(--ink); font-weight: 600; }
/* 工具箱页头：主标题右侧的工具标签（比面板内版本稍大）与右上角模式切换 */
.tb-tool-head { padding: 7px 14px; border-radius: 6px; font-size: 0.9375rem; margin-top: 6px; }
.tb-tool-head .q-icon { font-size: 18px; }
.scan-head-corner { display: flex; align-items: center; flex: none; margin-left: 12px; margin-top: 6px; }
.tb-mode-toggle .q-btn { font-size: 0.9375rem; padding: 6px 16px; min-height: 36px; }
.wave-box { width: 100%; height: 100%; min-height: 180px; border-radius: 4px; overflow: hidden;
  border: 1px solid var(--hairline); background: var(--page); position: relative; }
.wave-canvas { position: absolute; inset: 0; width: 100%; height: 100%; display: block; cursor: crosshair; touch-action: none; }

/* ---------- 播放页（仿网易云）：点底部播放条左侧弹出，左侧封面、右侧歌词滚动 ---------- */
.pb-info { cursor: pointer; border-radius: 8px; padding: 2px 8px 2px 2px; margin-left: -2px; transition: background-color 150ms ease; }
.pb-info:hover { background: var(--hover); }
.pb-cover { width: 36px; height: 36px; border-radius: 6px; object-fit: cover; flex: none; display: none; background: var(--hover); }
.np-panel { position: fixed; left: 0; right: 0; top: 0; bottom: 58px; z-index: 5000; display: flex; flex-direction: column;
  background: var(--paper); transform: translateY(104%); visibility: hidden; overflow: hidden;
  contain: layout paint; isolation: isolate;
  transition: transform 300ms cubic-bezier(0.22, 0.61, 0.36, 1), visibility 300ms; }
.np-panel.open { transform: translateY(0); visibility: visible; }
/* 氛围背景：用服务端预模糊好的小图放大铺满（不再用 filter: blur 实时模糊整个大图层） */
.np-bg { position: absolute; inset: -40px; background-size: cover; background-position: center;
  opacity: 0.34; pointer-events: none; }
.np-inner { position: relative; display: flex; flex-direction: column; width: 100%; height: 100%; min-height: 0; }
.np-head { display: flex; align-items: center; justify-content: space-between; gap: 16px; padding: 18px 24px 6px; flex: none; }
.np-head-main { min-width: 0; }
.np-song { font-size: 1.375rem; font-weight: 700; color: var(--ink-strong); line-height: 1.3;
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.np-artist { font-size: 0.875rem; color: var(--ink-60); margin-top: 4px;
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.np-close { border: 0; background: transparent; color: var(--ink-60); width: 36px; height: 36px; flex: none;
  border-radius: 8px; cursor: pointer; display: flex; align-items: center; justify-content: center; }
.np-close:hover { background: var(--hover); color: var(--ink); }
.np-close .material-icons { font-size: 26px; }
.np-body { flex: 1 1 0; min-height: 0; display: flex; gap: 24px; padding: 8px 32px 24px; align-items: stretch; }
.np-left { flex: 0 0 320px; display: flex; align-items: center; justify-content: center; }
.np-cover-wrap { position: relative; width: 300px; height: 300px; max-width: 100%; }
.np-cover { width: 100%; height: 100%; object-fit: cover; border-radius: 10px;
  box-shadow: 0 18px 44px rgba(0, 0, 0, 0.22); display: none; }
.np-cover-ph { position: absolute; inset: 0; border-radius: 10px; background: var(--hover); color: var(--ink-45);
  display: flex; align-items: center; justify-content: center; }
.np-cover-ph .material-icons { font-size: 72px; }
.np-lyrics { flex: 1 1 0; min-width: 0; overflow-y: auto; padding: 32px 8px; text-align: left; position: relative; scrollbar-width: thin; }
.np-lyric-line { font-size: 1rem; line-height: 1.5; color: var(--ink-45); padding: 7px 0;
  transition: color 180ms ease, transform 180ms ease; transform-origin: left center; white-space: pre-wrap; }
.np-lyric-line:hover { color: var(--ink-60); }
.np-lyric-line.active { color: var(--ink-strong); font-weight: 600; font-size: 1.125rem; }
.np-lyric-line.blank { min-height: 10px; padding: 0; pointer-events: none; }
.np-lyric-line.untimed { cursor: default; }
.np-lyric-empty { color: var(--ink-45); font-size: 0.9375rem; padding: 32px 0; text-align: center; }

/* ---------- 颜色工具类修正：Quasar 的 important 层（quasar_importants）优先于未分层 !important，
   把按钮上的 bg-primary / text-white / text-grey 覆盖写回更早的 quasar 层，保证墨色主按钮在明暗主题下都清晰 ---------- */
@layer quasar {
  .q-btn.bg-primary, .q-btn.bg-blue-6, .q-btn.bg-purple-6, .q-btn.bg-teal-6, .q-btn.bg-green-6, .q-btn.bg-red-5, .q-btn.bg-indigo-6 { background: var(--ink) !important; color: var(--paper) !important; }
  .q-btn.bg-primary:hover { background: color-mix(in srgb, var(--ink) 86%, var(--paper)) !important; }
  .q-btn.bg-primary:active { background: var(--ink-strong) !important; }
  .q-btn.text-white { color: var(--paper) !important; }
  .q-btn.text-grey-7, .q-btn.text-grey-8, .q-btn.text-grey-5 { color: var(--ink-60) !important; }
  .q-btn.text-primary { color: var(--ink) !important; }
}

/* ---------- 断线重连提示：改成与纸面主题一致的轻量提示，断线超过 4 秒才淡入 ---------- */
.nicegui-error-popup {
  left: 16px !important;
  bottom: 16px !important;
  margin: 0 !important;
  padding: 8px 12px !important;
  gap: 2px !important;
  border: 1px solid var(--hairline) !important;
  border-radius: 4px !important;
  background: var(--page) !important;
  color: var(--ink) !important;
  box-shadow: 0 8px 24px rgba(15, 15, 15, 0.12) !important;
  font-family: var(--font-sans) !important;
  font-size: 0.8125rem !important;
  line-height: 1.5 !important;
  transition-duration: 150ms !important;
}
.nicegui-error-popup > span:first-child { font-weight: 600 !important; }
.nicegui-error-popup > span:first-child::before { content: none !important; }
#popup[aria-hidden="false"] { transition-delay: 4000ms !important; }

/* ---------- 降低动效偏好 ---------- */
@media (prefers-reduced-motion: reduce) {
  *, *::before, *::after { transition-duration: 0.01ms !important; animation-duration: 0.01ms !important; }
}
</style>
''', shared=True)

ui.add_body_html('''
<script>
document.addEventListener('paste', async (e) => {
    const active = document.activeElement;
    if (active && (active.tagName === 'INPUT' || active.tagName === 'TEXTAREA' || active.isContentEditable)) return;
    const items = e.clipboardData?.items || [];
    for (let i = 0; i < items.length; i++) {
        if (items[i].type.indexOf('image') !== -1) {
            const file = items[i].getAsFile();
            const reader = new FileReader();
            reader.onload = function(event) { emitEvent('pasted_image', { image_data: event.target.result }); };
            reader.readAsDataURL(file);
        }
    }
});
document.addEventListener('change', (e) => {
    if (!e.target.classList?.contains('song-check')) return;
    const card = e.target.closest('.song-list .song-card');
    if (!card) return;
    emitEvent('song_check', { file: card.querySelector('.song-main').dataset.file, checked: e.target.checked });
});
document.addEventListener('click', (e) => {
    if (e.target.classList?.contains('song-check')) return;
    const card = e.target.closest('.song-list .song-card');
    if (!card) return;
    if (e.target.closest('.song-play')) {
        e.preventDefault();
        if (window.__pb) window.__pb.toggle(card.querySelector('.song-main').dataset.file);
        return;
    }
    emitEvent('song_click', { file: card.querySelector('.song-main').dataset.file });
});
document.addEventListener('dblclick', (e) => {
    if (e.target.closest('.song-play') || e.target.classList?.contains('song-check')) return;
    const card = e.target.closest('.song-list .song-card');
    if (card && window.__pb) window.__pb.toggle(card.querySelector('.song-main').dataset.file);
});
// 调色盘：自选颜色取色器（拖动时 50ms 防抖做本地预览，松手 change 时才落盘）
let __paletteColorTimer = null;
document.addEventListener('input', (e) => {
    if (!e.target || e.target.id !== 'customColorInput') return;
    const color = e.target.value;
    clearTimeout(__paletteColorTimer);
    __paletteColorTimer = setTimeout(() => emitEvent('palette_custom', { color: color, persist: false }), 50);
});
document.addEventListener('change', (e) => {
    if (e.target && e.target.id === 'customColorInput') {
        clearTimeout(__paletteColorTimer);
        emitEvent('palette_custom', { color: e.target.value, persist: true });
    }
});
document.addEventListener('click', (e) => {
    const b = e.target && e.target.closest ? e.target.closest('.custom-mode-btn') : null;
    if (b) emitEvent('palette_custom_mode', { mode: b.dataset.mode });
});
window.__uiTheme = 'light';
window.__uiAccent = '#e63946';
window.__uiFont = 100;
window.__uiTokens = null;
window.__uiPalette = 'paper';
window.__uiCustom = '#e63946';
window.__paletteVars = [];
window.__applyPaletteVars = function(tokens) {
    const root = document.documentElement;
    (window.__paletteVars || []).forEach(function(k) { root.style.removeProperty(k); });
    window.__paletteVars = [];
    if (!tokens) return;
    Object.keys(tokens).forEach(function(k) {
        root.style.setProperty(k, tokens[k]);
        window.__paletteVars.push(k);
    });
};
window.applyFontScale = function(scale) {
    window.__uiFont = scale;
    document.documentElement.style.fontSize = (scale / 100 * 16) + 'px';
};
window.applyTheme = function(theme, accent, fontScale, tokens, palette, customColor) {
    window.__uiTheme = theme;
    if (accent) window.__uiAccent = accent;
    if (fontScale) window.__uiFont = fontScale;
    window.__uiTokens = tokens || null;
    if (palette) window.__uiPalette = palette;
    if (customColor) window.__uiCustom = customColor;
    const prefersDark = window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches;
    const dark = theme === 'dark' || (theme === 'auto' && prefersDark);
    if (window.Quasar && window.Quasar.Dark && window.Quasar.Dark.set) {
        window.Quasar.Dark.set(dark);
    }
    document.body.classList.toggle('body--dark', dark);
    document.documentElement.classList.toggle('dark-ui', dark);
    // 调色盘变量（整页底色/卡片/文字/描边）先盖上去，再读一次当前墨色给 Quasar 组件用
    window.__applyPaletteVars(window.__uiTokens);
    const acc = window.__uiAccent;
    const inkNow = (getComputedStyle(document.documentElement).getPropertyValue('--ink') || '#37352f').trim();
    document.documentElement.style.setProperty('--q-primary', inkNow);
    document.body.style.setProperty('--q-primary', inkNow);
    document.documentElement.style.setProperty('--accent', acc);
    const semantic = {'--q-positive': '#2a9d8f', '--q-negative': '#eb5757', '--q-warning': '#b07d1a', '--q-info': '#457b9d'};
    Object.keys(semantic).forEach(function (k) { document.documentElement.style.setProperty(k, semantic[k]); });
    window.applyFontScale(window.__uiFont);
    const mode = dark ? 'dark' : 'light';
    const pal = window.__uiPalette;
    document.querySelectorAll('.palette-card').forEach(function(el) {
        let on = el.dataset.palette === pal;
        if (on && el.dataset.palette === 'custom') on = el.dataset.mode === mode;
        el.classList.toggle('active', on);
    });
    const panel = document.getElementById('custom-panel');
    if (panel) {
        const showPanel = (pal === 'custom');
        if (showPanel && panel.style.display === 'none') {
            panel.style.display = '';
            // 面板刚从隐藏变显示时滚到可见位置，免得用户还要往下翻
            setTimeout(function() { try { panel.scrollIntoView({ block: 'nearest', behavior: 'smooth' }); } catch (e) {} }, 40);
        } else if (!showPanel) {
            panel.style.display = 'none';
        }
    }
    document.querySelectorAll('.custom-mode-btn').forEach(function(el) {
        el.classList.toggle('active', el.dataset.mode === mode);
    });
    const ci = document.getElementById('customColorInput');
    if (ci && window.__uiCustom && ci.value.toLowerCase() !== String(window.__uiCustom).toLowerCase()) {
        ci.value = window.__uiCustom;
    }
    const nowName = document.getElementById('paletteNowName');
    const activeCard = document.querySelector('.palette-card.active');
    if (nowName && activeCard) nowName.textContent = activeCard.dataset.name || '';
};
if (window.matchMedia) {
    window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change', () => {
        if (window.__uiTheme === 'auto') {
            window.applyTheme('auto', window.__uiAccent, window.__uiFont, window.__uiTokens, window.__uiPalette, window.__uiCustom);
        }
    });
}
// 窗口重新获得焦点 / 恢复可见 / 网络恢复时，若长连接已断开就立即重连，不等 socket.io 退避计时
window.__nudgeReconnect = function () {
    try { if (window.socket && window.socket.connected === false) window.socket.connect(); } catch (e) {}
};
window.addEventListener('focus', window.__nudgeReconnect);
window.addEventListener('online', window.__nudgeReconnect);
document.addEventListener('visibilitychange', function () {
    if (!document.hidden) window.__nudgeReconnect();
});
</script>
''', shared=True)

PLAYER_BAR_HTML = r'''
<div id="playerBar" class="player-bar">
  <div class="pb-info" id="pbInfo" title="点击查看歌词与专辑">
    <img id="pbCover" class="pb-cover" alt="">
    <div class="pb-icon" id="pbIcon"><span class="material-icons">music_note</span></div>
    <div class="pb-meta">
      <div class="pb-title" id="pbTitle">未在播放</div>
      <div class="pb-sub" id="pbSub">点击歌曲前的 ▶ 或双击歌曲开始播放</div>
    </div>
  </div>
  <button type="button" class="pb-btn" id="pbPrev" title="上一首"><span class="material-icons">skip_previous</span></button>
  <button type="button" class="pb-btn pb-main" id="pbPlay" title="播放 / 暂停（空格）"><span class="material-icons">play_arrow</span></button>
  <button type="button" class="pb-btn" id="pbNext" title="下一首"><span class="material-icons">skip_next</span></button>
  <div class="pb-progress">
    <span class="pb-time" id="pbCur">0:00</span>
    <input type="range" id="pbSeek" class="pb-range" min="0" max="1000" step="1" value="0" aria-label="播放进度">
    <span class="pb-time" id="pbDur">0:00</span>
  </div>
  <button type="button" class="pb-btn" id="pbMode" title="列表循环"><span class="material-icons">repeat</span></button>
  <div class="pb-vol">
    <button type="button" class="pb-btn" id="pbMute" title="静音"><span class="material-icons" id="pbVolIcon">volume_up</span></button>
    <input type="range" id="pbVol" class="pb-range pb-vol-range" min="0" max="100" step="1" value="80" aria-label="音量">
  </div>
  <audio id="localAudio" preload="metadata"></audio>
</div>
<div id="npPanel" class="np-panel">
  <div class="np-bg" id="npBg"></div>
  <div class="np-inner">
    <div class="np-head">
      <div class="np-head-main">
        <div class="np-song" id="npSong">未在播放</div>
        <div class="np-artist" id="npArtist">点击底部左侧的封面 / 歌名打开播放页</div>
      </div>
      <button type="button" class="np-close" id="npClose" title="收起播放页（Esc）">
        <span class="material-icons">keyboard_arrow_down</span>
      </button>
    </div>
    <div class="np-body">
      <div class="np-left">
        <div class="np-cover-wrap">
          <img id="npCover" class="np-cover" alt="">
          <div class="np-cover-ph" id="npCoverPh"><span class="material-icons">album</span></div>
        </div>
      </div>
      <div class="np-lyrics" id="npLyrics">
        <div class="np-lyric-empty">暂无歌词</div>
      </div>
    </div>
  </div>
</div>
'''

ui.add_body_html(r'''
<script>
(function () {
  if (window.__pb) return;
  const S = {file: null, mode: 'loop', audio: null, bound: false, seeking: false};
  try { S.mode = localStorage.getItem('pbMode') || 'loop'; } catch (e) {}
  function $(id) { return document.getElementById(id); }
  function fmt(t) { if (!isFinite(t) || t < 0) return '0:00'; t = Math.floor(t); return Math.floor(t / 60) + ':' + String(t % 60).padStart(2, '0'); }
  function queue() { return Array.from(document.querySelectorAll('.song-list .song-main')).map(el => el.dataset.file); }
  function baseName(f) { return f ? f.split('/').pop() : ''; }
  function dirName(f) { const p = f.split('/'); p.pop(); return p.join('/'); }
  function setSub(txt) { const el = $('pbSub'); if (el) el.textContent = txt; }
  function setFill(el) { if (!el) return; const min = +el.min || 0, max = +el.max || 100; const p = ((+el.value) - min) / (max - min) * 100; el.style.setProperty('--pb-fill', p + '%'); }
  function dialogOpen() { return Array.from(document.querySelectorAll('.q-dialog')).some(d => d.getClientRects().length > 0); }
  function updateModeIcon() {
    const b = $('pbMode'); if (!b) return;
    const icons = {loop: 'repeat', one: 'repeat_one', shuffle: 'shuffle'};
    const titles = {loop: '列表循环', one: '单曲循环', shuffle: '随机播放'};
    const sp = b.querySelector('.material-icons') || b;
    sp.textContent = icons[S.mode] || 'repeat';
    b.title = titles[S.mode] || '';
  }
  function updateVolIcon() {
    const a = S.audio, ic = $('pbVolIcon'); if (!a || !ic) return;
    ic.textContent = (a.muted || a.volume === 0) ? 'volume_off' : (a.volume < 0.5 ? 'volume_down' : 'volume_up');
  }
  function highlight() {
    document.querySelectorAll('.song-list .song-card').forEach(c => {
      const m = c.querySelector('.song-main'); const f = m ? m.dataset.file : null;
      const on = !!(S.file && f === S.file);
      c.classList.toggle('playing-card', on);
      const ic = c.querySelector('.song-play .material-icons');
      if (ic) ic.textContent = (on && S.audio && !S.audio.paused) ? 'pause' : 'play_arrow';
    });
  }
  function refreshPlayIcon() {
    const b = $('pbPlay'); if (b) { const ic = b.querySelector('.material-icons') || b; ic.textContent = (S.audio && !S.audio.paused && S.file) ? 'pause' : 'play_arrow'; }
    highlight();
  }
  function updateTime() {
    const a = S.audio; if (!a) return;
    const cur = $('pbCur'), dur = $('pbDur'), seek = $('pbSeek');
    if (dur) dur.textContent = fmt(a.duration);
    if (seek && !S.seeking) { const v = (isFinite(a.duration) && a.duration > 0) ? Math.round(a.currentTime / a.duration * 1000) : 0; seek.value = v; setFill(seek); }
    if (cur && !S.seeking) cur.textContent = fmt(a.currentTime);
    npSync(a.currentTime);
  }
  function playFile(file, autoplay) {
    const a = S.audio; if (!a || !file) return;
    S.file = file;
    a.src = '/api/audio?file=' + encodeURIComponent(file);
    const title = $('pbTitle');
    if (title) title.textContent = baseName(file);
    setSub((dirName(file) ? dirName(file) + ' · ' : '') + '本地播放');
    if (autoplay !== false) { const p = a.play(); if (p && p.catch) p.catch(() => { setSub('无法播放此文件（格式可能不受支持）'); refreshPlayIcon(); }); }
    setCover(file);
    npLoad(file);
    refreshPlayIcon();
  }

  /* ---------- 播放页（左封面 / 右歌词，仿网易云） ---------- */
  const NP = {open: false, file: null, info: null, lines: [], timed: false, active: -1, coverFile: null};

  function setCover(file) {
    const url = file ? '/api/cover?file=' + encodeURIComponent(file) : '';
    const bgUrl = file ? url + '&blur=1' : '';
    const pb = $('pbCover'), np = $('npCover'), ph = $('npCoverPh'), bg = $('npBg'), ic = $('pbIcon');
    NP.coverFile = file || null;
    function hide() {
      if (pb) pb.style.display = 'none';
      if (np) np.style.display = 'none';
      if (ph) ph.style.display = 'flex';
      if (ic) ic.style.display = 'flex';
      if (bg) bg.style.backgroundImage = '';
    }
    if (!url) { hide(); return; }
    const probe = new Image();
    probe.onload = function () {
      if (NP.coverFile !== file) return;
      if (pb) { pb.src = url; pb.style.display = 'block'; }
      if (ic) ic.style.display = 'none';
      if (np) { np.src = url; np.style.display = 'block'; }
      if (ph) ph.style.display = 'none';
      if (bg) bg.style.backgroundImage = 'url("' + bgUrl + '")';
    };
    probe.onerror = hide;
    probe.src = url;
  }

  function npParse(lrc) {
    const out = [];
    let offset = 0;
    const meta = /\[offset:\s*([+-]?\d+)\s*\]/i.exec(lrc || '');
    if (meta) offset = parseInt(meta[1], 10) / 1000.0;
    (lrc || '').split(/\r?\n/).forEach(function (raw) {
      const line = raw.trim();
      if (!line) return;
      if (/^\[(ti|ar|al|by|au|re|ve|tool|length|hash|encoding|kana)[:;]/i.test(line)) return;
      const times = line.match(/\[(\d{1,3}):(\d{1,2}(?:\.\d{1,3})?)\]/g) || [];
      const text = line.replace(/\[[^\]]*\]/g, '').trim();
      if (!times.length) {
        if (text) out.push({t: -1, text: text});
        return;
      }
      times.forEach(function (m) {
        const p = /\[(\d{1,3}):(\d{1,2}(?:\.\d{1,3})?)\]/.exec(m);
        out.push({t: parseInt(p[1], 10) * 60 + parseFloat(p[2]) - offset, text: text});
      });
    });
    const hasTimed = out.some(function (l) { return l.t >= 0; });
    return {lines: hasTimed ? out.filter(function (l) { return l.t >= 0; }) : out, timed: hasTimed};
  }

  function npLoad(file) {
    if (!file) { NP.info = null; NP.file = null; if (NP.open) renderNP(); return; }
    if (NP.file === file && NP.info) { if (NP.open) renderNP(); return; }
    NP.file = file; NP.info = null;
    fetch('/api/npinfo?file=' + encodeURIComponent(file))
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (info) {
        if (NP.file !== file) return;
        NP.info = info || {title: baseName(file), artist: '', album: '', lrc: ''};
        if (NP.open) renderNP();
      })
      .catch(function () {
        if (NP.file === file) { NP.info = {title: baseName(file), artist: '', album: '', lrc: ''}; if (NP.open) renderNP(); }
      });
  }

  function renderNP() {
    const song = $('npSong'), artist = $('npArtist'), box = $('npLyrics');
    if (!song || !box) return;
    const info = NP.info;
    song.textContent = info ? (info.title || baseName(NP.file) || '未在播放') : (S.file ? baseName(S.file) : '未在播放');
    const sub = info ? [info.artist, info.album].filter(Boolean).join(' · ') : '';
    artist.textContent = sub || '暂无标签信息';
    const parsed = npParse(info ? info.lrc : '');
    NP.lines = parsed.lines; NP.timed = parsed.timed; NP.active = -1;
    box.innerHTML = '';
    if (!NP.lines.length) {
      const d = document.createElement('div');
      d.className = 'np-lyric-empty';
      d.textContent = '暂无歌词';
      box.appendChild(d);
      return;
    }
    NP.lines.forEach(function (l) {
      const d = document.createElement('div');
      d.className = 'np-lyric-line' + (l.t < 0 ? ' untimed' : '') + (l.text ? '' : ' blank');
      d.textContent = l.text || '';
      if (l.t >= 0) {
        d.addEventListener('click', function () {
          const a = S.audio;
          if (a && isFinite(a.duration)) { a.currentTime = Math.max(0, l.t); npSync(a.currentTime, true); }
        });
      }
      box.appendChild(d);
    });
  }

  function npSync(cur, force) {
    if (!NP.open || !NP.timed || !NP.lines.length) return;
    const box = $('npLyrics');
    if (!box) return;
    let idx = -1;
    for (let i = 0; i < NP.lines.length; i++) {
      if (NP.lines[i].t <= cur + 0.25) idx = i; else break;
    }
    if (idx === NP.active && !force) return;
    if (NP.active >= 0 && box.children[NP.active]) box.children[NP.active].classList.remove('active');
    NP.active = idx;
    if (idx >= 0 && box.children[idx]) {
      const el = box.children[idx];
      el.classList.add('active');
      box.scrollTo({top: Math.max(0, el.offsetTop - box.clientHeight * 0.38), behavior: force ? 'auto' : 'smooth'});
    }
  }

  function npOpen() {
    const p = $('npPanel'), bar = $('playerBar');
    if (!p) return;
    NP.open = true;
    p.style.bottom = ((bar && bar.offsetHeight) || 58) + 'px';
    p.classList.add('open');
    if (S.file) { npLoad(S.file); setCover(S.file); }
    renderNP();
    npSync(S.audio ? S.audio.currentTime : 0, true);
  }
  function npClosePanel() {
    const p = $('npPanel');
    if (!p) return;
    NP.open = false;
    p.classList.remove('open');
  }
  function npToggle() { NP.open ? npClosePanel() : npOpen(); }
  function toggle(file) {
    const a = S.audio; if (!a) return;
    if (file && S.file === file) { if (a.paused) { a.play().catch(() => {}); } else { a.pause(); } refreshPlayIcon(); return; }
    if (!file && !S.file) { const q = queue(); if (q.length) playFile(q[0]); return; }
    if (file) playFile(file);
  }
  function next(step) {
    const q = queue(); if (!q.length) return;
    if (S.mode === 'shuffle' && q.length > 1) { let i; do { i = Math.floor(Math.random() * q.length); } while (q[i] === S.file); playFile(q[i]); return; }
    let i = S.file ? q.indexOf(S.file) : -1;
    if (i < 0) { playFile(q[0]); return; }
    playFile(q[(i + step + q.length) % q.length]);
  }
  function renamed(map, updateList = false) {
    if (!map) return;
    // 仅拖拽排序保留原列表；服务端已重建的卡片不能再应用一次改名映射。
    if (updateList) document.querySelectorAll('.song-list .song-card').forEach(el => {
      const m = el.querySelector('.song-main'); if (!m) return;
      const cur = m.dataset.file;
      if (cur && map[cur]) {
        const nf = map[cur];
        m.dataset.file = nf; m.title = nf; el.title = nf;
        const fe = el.querySelector('.song-file'); if (fe) fe.textContent = baseName(nf);
      }
    });
    if (S.file && map[S.file]) {
      S.file = map[S.file];
      const t = $('pbTitle'); if (t) t.textContent = baseName(S.file);
    }
    highlight();
  }
  function updatePlaylist() { if (S.file && !queue().includes(S.file)) highlight(); }
  function bind() {
    const a = $('localAudio'); if (!a || S.bound) return false;
    S.audio = a; S.bound = true;
    a.addEventListener('timeupdate', updateTime);
    a.addEventListener('loadedmetadata', updateTime);
    a.addEventListener('durationchange', updateTime);
    a.addEventListener('ended', function () {
      if (S.mode === 'one' && S.file) { a.currentTime = 0; const p = a.play(); if (p && p.catch) p.catch(() => {}); }
      else next(1);
    });
    a.addEventListener('play', refreshPlayIcon);
    a.addEventListener('pause', refreshPlayIcon);
    a.addEventListener('error', function () { setSub('无法播放此文件（格式可能不受支持或文件已移动）'); refreshPlayIcon(); });
    const b = $('pbPlay'); if (b) b.addEventListener('click', () => toggle(null));
    const pv = $('pbPrev'); if (pv) pv.addEventListener('click', () => next(-1));
    const nx = $('pbNext'); if (nx) nx.addEventListener('click', () => next(1));
    const md = $('pbMode'); if (md) md.addEventListener('click', () => {
      const order = ['loop', 'one', 'shuffle'];
      S.mode = order[(order.indexOf(S.mode) + 1) % order.length];
      try { localStorage.setItem('pbMode', S.mode); } catch (e) {}
      updateModeIcon();
    });
    const seek = $('pbSeek');
    if (seek) {
      seek.addEventListener('input', () => {
        S.seeking = true; setFill(seek);
        if (a && isFinite(a.duration)) { const cur = $('pbCur'); if (cur) cur.textContent = fmt(a.duration * (+seek.value) / 1000); }
      });
      seek.addEventListener('change', () => {
        S.seeking = false;
        if (a && isFinite(a.duration)) a.currentTime = a.duration * (+seek.value) / 1000;
      });
    }
    const vol = $('pbVol');
    let sv = 80; try { const raw = localStorage.getItem('pbVol'); if (raw !== null) sv = +raw; } catch (e) {}
    if (vol) {
      vol.value = sv; setFill(vol); a.volume = Math.max(0, Math.min(1, sv / 100));
      vol.addEventListener('input', () => { a.volume = (+vol.value) / 100; a.muted = false; setFill(vol); try { localStorage.setItem('pbVol', vol.value); } catch (e) {} updateVolIcon(); });
    }
    const mute = $('pbMute'); if (mute) mute.addEventListener('click', () => { a.muted = !a.muted; updateVolIcon(); });
    const info = $('pbInfo'); if (info) info.addEventListener('click', npToggle);
    const npc = $('npClose'); if (npc) npc.addEventListener('click', npClosePanel);
    updateModeIcon(); updateVolIcon(); updateTime(); setCover(S.file || null);
    const list = document.querySelector('.song-list');
    if (list) new MutationObserver(() => highlight()).observe(list, {childList: true});
    return true;
  }
  window.__pb = {toggle, playFile, next, queue, renamed, updatePlaylist};
  const timer = setInterval(() => { if (bind()) clearInterval(timer); }, 200);
  document.addEventListener('keydown', (e) => {
    if (e.code !== 'Space' || e.repeat) return;
    const ae = document.activeElement;
    if (ae && (ae.tagName === 'INPUT' || ae.tagName === 'TEXTAREA' || ae.tagName === 'SELECT' || ae.isContentEditable)) return;
    if (dialogOpen()) return;
    const bar = $('playerBar'); if (!bar || bar.offsetParent === null) return;
    e.preventDefault(); if (window.__pb) window.__pb.toggle(null);
  });
  document.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape' || dialogOpen()) return;
    if (NP.open) { NP.open = false; const p = $('npPanel'); if (p) p.classList.remove('open'); }
  });
})();
</script>
''', shared=True)

# ================= 右键菜单：文件夹卡片 / 歌曲行 / 列表空白处 =================
CTX_MENU_HTML = '''
<div id="mp3CtxMenu" class="ctx-menu"></div>
<script>
(function () {
  if (window.__mp3Ctx) return;
  const menu = document.getElementById('mp3CtxMenu');

  function close() { menu.style.display = 'none'; menu.innerHTML = ''; }
  function clip() { return window.__mp3Clip || null; }

  function item(icon, label, kind, action, path, danger) {
    const d = document.createElement('div');
    d.className = 'ctx-menu-item' + (danger ? ' danger' : '');
    d.innerHTML = '<span class="material-icons">' + icon + '</span><span>' + label + '</span>';
    d.addEventListener('click', function (ev) {
      ev.stopPropagation();
      close();
      emitEvent('ctx_action', { kind: kind, action: action, path: path });
    });
    return d;
  }
  function sep() { const d = document.createElement('div'); d.className = 'ctx-menu-sep'; return d; }
  function note(label) {
    const d = document.createElement('div');
    d.className = 'ctx-menu-note';
    d.textContent = label;
    return d;
  }

  function show(e, kind, path) {
    e.preventDefault(); e.stopPropagation();
    const c = clip();
    menu.innerHTML = '';
    if (kind === 'song') {
      menu.appendChild(item('visibility', '查看（右侧详情）', 'song', 'view', path));
      menu.appendChild(item('play_arrow', '播放', 'song', 'play', path));
      menu.appendChild(sep());
      menu.appendChild(item('folder_open', '在资源管理器中显示', 'song', 'explorer', path));
      menu.appendChild(item('content_copy', '复制', 'song', 'copy', path));
      menu.appendChild(item('content_cut', '剪切', 'song', 'cut', path));
      menu.appendChild(sep());
      menu.appendChild(item('drive_file_rename_outline', '重命名', 'song', 'rename', path));
      menu.appendChild(item('delete', '删除（到回收站）', 'song', 'delete', path, true));
      menu.appendChild(sep());
      menu.appendChild(item('info', '属性', 'song', 'props', path));
    } else if (kind === 'folder') {
      menu.appendChild(item('open_in_new', '打开', 'folder', 'open', path));
      menu.appendChild(item('launch', '在资源管理器中打开', 'folder', 'explorer', path));
      menu.appendChild(sep());
      menu.appendChild(item('content_copy', '复制', 'folder', 'copy', path));
      menu.appendChild(item('content_cut', '剪切', 'folder', 'cut', path));
      if (c) menu.appendChild(item('content_paste', '粘贴到文件夹内', 'folder', 'paste', path));
      menu.appendChild(sep());
      menu.appendChild(item('drive_file_rename_outline', '重命名', 'folder', 'rename', path));
      menu.appendChild(item('delete', '删除（到回收站）', 'folder', 'delete', path, true));
      menu.appendChild(sep());
      menu.appendChild(item('info', '属性', 'folder', 'props', path));
    } else {
      menu.appendChild(item('create_new_folder', '新建文件夹', 'area', 'new_folder', null));
      if (c) menu.appendChild(item('content_paste', c.op === 'cut' ? '粘贴（剪切）' : '粘贴（复制）', 'area', 'paste', null));
      menu.appendChild(sep());
      menu.appendChild(item('refresh', '刷新列表', 'area', 'refresh', null));
      menu.appendChild(item('folder_special', '修改文件夹目录', 'area', 'change_dir', null));
      menu.appendChild(sep());
      menu.appendChild(item('info', '当前文件夹属性', 'area', 'props_here', null));
    }
    menu.style.display = 'block';
    menu.style.left = '0px'; menu.style.top = '0px';
    const r = menu.getBoundingClientRect();
    const x = Math.min(e.clientX, window.innerWidth - r.width - 8);
    const y = Math.min(e.clientY, window.innerHeight - r.height - 8);
    menu.style.left = Math.max(4, x) + 'px';
    menu.style.top = Math.max(4, y) + 'px';
  }

  document.addEventListener('contextmenu', function (e) {
    if (window.__mp3CtxHidden && window.__mp3CtxHidden()) return;
    const sc = e.target.closest('.song-card');
    const fc = e.target.closest('.folder-card');
    if (sc && sc.querySelector('.song-main') && sc.querySelector('.song-main').dataset.file) {
      show(e, 'song', sc.querySelector('.song-main').dataset.file);
    } else if (fc && fc.dataset.path) {
      show(e, 'folder', fc.dataset.path);
    } else if (e.target.closest('.list-panel')
               && !e.target.closest('.q-btn, .q-field, .q-toggle, input, textarea, select')) {
      // 列表面板内（含列表下方空白）→ 空白处菜单；按钮/输入控件上保留默认菜单
      show(e, 'area', null);
    }
    // 其余位置保留浏览器默认菜单
  }, true);
  document.addEventListener('click', close);
  window.addEventListener('blur', close);
  document.addEventListener('scroll', close, true);
  document.addEventListener('keydown', function (e) { if (e.key === 'Escape') close(); });

  window.__mp3Ctx = { setClip: function (c) { window.__mp3Clip = c || null; } };
})();
</script>
'''
ui.add_body_html(CTX_MENU_HTML, shared=True)

CTX_MENU_CSS = '''
/* 右键菜单（文件夹 / 歌曲 / 列表空白处） */
.ctx-menu { position: fixed; z-index: 9500; min-width: 180px; padding: 5px; background: var(--paper);
  border: 1px solid var(--hairline); border-radius: 8px; box-shadow: 0 12px 32px rgba(0, 0, 0, 0.2);
  display: none; user-select: none; }
.ctx-menu-item { display: flex; align-items: center; gap: 9px; padding: 6px 10px; border-radius: 6px;
  font-size: 0.8125rem; line-height: 1.4; color: var(--ink); cursor: pointer; white-space: nowrap; }
.ctx-menu-item:hover { background: var(--hover); }
.ctx-menu-item .material-icons { font-size: 16px; color: var(--ink-60); }
.ctx-menu-item.danger { color: var(--marker-red, #d33); }
.ctx-menu-item.danger .material-icons { color: var(--marker-red, #d33); }
.ctx-menu-sep { height: 1px; background: var(--rule); margin: 4px 6px; }
.ctx-menu-note { padding: 4px 10px; font-size: 0.75rem; color: var(--ink-60); white-space: nowrap; }
'''
ui.add_head_html(f'<style>{CTX_MENU_CSS}</style>', shared=True)

# ================= 右键菜单动作：剪切/复制/粘贴、重命名、删除、属性 =================
_CTX_BAD_CHARS = set('\\/:*?"<>|')


def _ctx_sync_clip():
    """把剪贴板状态同步给前端右键菜单（决定是否显示「粘贴」项）。"""
    c = state.get('clip')
    payload = None if not (c and c['paths']) else {'op': c['op'], 'n': len(c['paths'])}
    ui.run_javascript('window.__mp3Ctx && window.__mp3Ctx.setClip(' +
                      json.dumps(payload, ensure_ascii=False) + ');')


def _ctx_abs(rel):
    return os.path.join(state['folder_path'], rel) if rel else state['folder_path']


def _ctx_valid_name(name):
    name = (name or '').strip()
    if not name or name in ('.', '..') or any(ch in _CTX_BAD_CHARS for ch in name):
        return None
    return name


def _ctx_unique_dest(dst_dir, name):
    """目标目录里重名时自动加 " (2)"、" (3)" 后缀。"""
    base, ext = os.path.splitext(name)
    cand = os.path.join(dst_dir, name)
    n = 2
    while os.path.exists(cand):
        cand = os.path.join(dst_dir, f'{base} ({n}){ext}')
        n += 1
    return cand


def _fmt_size(n):
    for unit in ('B', 'KB', 'MB', 'GB', 'TB'):
        if n < 1024 or unit == 'TB':
            return f'{n:.1f} {unit}' if unit != 'B' else f'{int(n)} B'
        n /= 1024


def _dir_stats(abs_dir):
    """递归统计目录：歌曲数、子文件夹总数、总大小、最近修改时间。"""
    songs = subdirs = 0
    total = 0
    mtime = 0.0
    for root, dirs, files in os.walk(abs_dir, onerror=lambda _e: None):
        subdirs += len(dirs)
        try:
            mtime = max(mtime, os.stat(root).st_mtime)
        except OSError:
            pass
        for name in files:
            if not audio_tags.is_library_audio(name):
                continue
            songs += 1
            try:
                st = os.stat(os.path.join(root, name))
                total += st.st_size
                mtime = max(mtime, st.st_mtime)
            except OSError:
                pass
    return songs, subdirs, total, mtime


def _ctx_current_dir_broken(rel):
    cur = state.get('current_dir')
    return bool(cur and (cur == rel or cur.startswith(rel + '/')))


async def _ctx_paste(target_rel):
    c = state.get('clip')
    if not c or not c['paths']:
        ui.notify('剪贴板是空的', type='info')
        return
    folder = state['folder_path']
    target_dir = os.path.join(folder, target_rel)
    if not os.path.isdir(target_dir):
        ui.notify('目标文件夹不存在', type='warning')
        return
    op = c['op']

    def work():
        ok = 0
        skipped = []
        for rel in c['paths']:
            src = os.path.join(folder, rel)
            name = os.path.basename(rel)
            if not os.path.exists(src):
                skipped.append(name)
                continue
            s = os.path.normcase(os.path.abspath(src))
            t = os.path.normcase(os.path.abspath(target_dir))
            # 目标 == 源，或目标在源目录内部（复制会无限递归 / 剪切会套娃）→ 跳过
            if t == s or t.startswith(s + os.sep):
                skipped.append(name)
                continue
            try:
                dest = _ctx_unique_dest(target_dir, name)
                if op == 'cut':
                    shutil.move(src, dest)
                elif os.path.isdir(src):
                    shutil.copytree(src, dest)
                else:
                    shutil.copy2(src, dest)
                ok += 1
            except Exception:
                skipped.append(name)
        return ok, skipped

    ok, skipped = await run.io_bound(work)
    if op == 'cut' and state['clip'] is c:
        state['clip'] = None
        _ctx_sync_clip()
    await run.io_bound(load_mp3_files)
    render_list.refresh()
    render_editor.refresh()
    msg = []
    if ok:
        msg.append(('移动' if op == 'cut' else '复制') + f' {ok} 项')
    if skipped:
        msg.append('跳过：' + '、'.join(skipped))
    ui.notify('；'.join(msg) or '没有可粘贴的内容', type='positive' if ok else 'warning')


def _ctx_new_folder_dialog():
    """在当前浏览目录新建文件夹（默认名自动去重）。"""
    cur = state.get('current_dir') or ''

    def default_name():
        cand = '新建文件夹'
        n = 2
        while os.path.exists(_ctx_abs((cur + '/' + cand) if cur else cand)):
            cand = f'新建文件夹 ({n})'
            n += 1
        return cand

    with ui.dialog() as dlg, ui.card().classes('w-[420px] surface'):
        ui.label('新建文件夹').classes('panel-title')
        ui.label('位置：' + (cur or '根目录')).classes('text-xs text-gray-400')
        inp = ui.input('文件夹名称', value=default_name()).classes('w-full').props('outlined dense')

        def do_create():
            name = _ctx_valid_name(inp.value)
            if name is None:
                ui.notify('名称不能为空，且不能包含 \\ / : * ? " < > |', type='warning')
                return
            new_rel = (cur + '/' + name) if cur else name
            new_abs = _ctx_abs(new_rel)
            if os.path.exists(new_abs):
                ui.notify('已存在同名文件或文件夹', type='warning')
                return
            try:
                os.makedirs(new_abs)
            except OSError as ex:
                ui.notify(f'创建失败：{ex}', type='negative')
                return
            dlg.close()
            load_mp3_files()
            render_list.refresh()
            ui.notify('已创建文件夹：' + name, type='positive')

        with ui.row().classes('w-full justify-end gap-2 mt-2'):
            ui.button('取消', on_click=dlg.close).props('flat color=grey-7 no-caps')
            ui.button('创建', on_click=do_create).props('unelevated color=primary no-caps')
    dlg.open()


def _ctx_rename_dialog(kind, rel):
    old_abs = _ctx_abs(rel)
    if not os.path.exists(old_abs):
        ui.notify('文件或文件夹不存在（可能已被移动或删除）', type='warning')
        return
    parent_rel = rel.rsplit('/', 1)[0] if '/' in rel else ''
    old_name = rel.rsplit('/', 1)[-1]
    ext = os.path.splitext(old_name)[1] if kind == 'song' else ''
    with ui.dialog() as dlg, ui.card().classes('w-[420px] surface'):
        ui.label('重命名' + ('文件夹' if kind == 'folder' else '歌曲')).classes('panel-title')
        inp = ui.input('新名称', value=old_name).classes('w-full').props('outlined dense')
        if kind == 'song':
            ui.label('自动保留扩展名；同名 .lrc 歌词文件会一并重命名。').classes('text-xs text-gray-400')

        def do_rename():
            name = _ctx_valid_name(inp.value)
            if name is None:
                ui.notify('名称不能为空，且不能包含 \\ / : * ? " < > |', type='warning')
                return
            if kind == 'song' and ext and not name.lower().endswith(ext.lower()):
                name += ext
            new_rel = (parent_rel + '/' + name) if parent_rel else name
            if new_rel == rel:
                dlg.close()
                return
            if old_abs != _ctx_abs(rel):
                ui.notify('音乐库已切换，请重新选择要改名的文件', type='warning')
                dlg.close()
                return
            if kind == 'song':
                count, failed, final_names = apply_renames([(rel, new_rel)])
                if not count:
                    ui.notify('重命名失败，请检查音频或歌词重名、占用及错误日志', type='warning')
                    return
                dlg.close()
                apply_rename_result(final_names, count, failed, '已重命名')
                return
            new_abs = _ctx_abs(new_rel)
            if os.path.exists(new_abs):
                ui.notify('已存在同名文件或文件夹', type='warning')
                return
            try:
                os.rename(old_abs, new_abs)
            except OSError as ex:
                ui.notify(f'重命名失败：{ex}', type='negative')
                return
            dlg.close()
            c = state.get('clip')
            if c:
                keep = [p for p in c['paths'] if p != rel and not p.startswith(rel + '/')]
                state['clip'] = {'op': c['op'], 'paths': keep} if keep else None
            if kind == 'folder' and _ctx_current_dir_broken(rel):
                state['current_dir'] = ''
            load_mp3_files()
            render_list.refresh()
            render_editor.refresh()
            ui.run_javascript('window.__pb && window.__pb.renamed(' +
                              json.dumps({rel: new_rel}, ensure_ascii=False) + ');')
            ui.notify('已重命名', type='positive')

        with ui.row().classes('w-full justify-end gap-2 mt-2'):
            ui.button('取消', on_click=dlg.close).props('flat color=grey-7 no-caps')
            ui.button('确定', on_click=do_rename).props('unelevated color=primary no-caps')
    dlg.open()


async def _ctx_delete_dialog(kind, rel):
    abs_path = _ctx_abs(rel)
    if not os.path.exists(abs_path):
        ui.notify('文件或文件夹不存在（可能已被移动或删除）', type='warning')
        return
    name = rel.rsplit('/', 1)[-1]
    stat_txt = ''
    if kind == 'folder':
        songs, _subdirs, total, _mt = await run.io_bound(_dir_stats, abs_path)
        stat_txt = f'「{name}」及其中全部内容（{songs} 首歌曲，{_fmt_size(total)}）'
    else:
        stat_txt = f'「{name}」'
    with ui.dialog() as dlg, ui.card().classes('w-[460px] surface'):
        ui.label('确认删除').classes('panel-title')
        ui.label(stat_txt + ('将移入回收站。' if _HAS_TRASH else '将被永久删除！')).classes(
            'text-sm text-gray-500 leading-relaxed')
        if not _HAS_TRASH:
            ui.label('未找到 send2trash，删除无法从回收站恢复！').classes('text-xs text-red-500')
        with ui.row().classes('w-full justify-end gap-2 mt-3'):
            ui.button('取消', on_click=dlg.close).props('flat color=grey-7 no-caps')

            def do_delete():
                dlg.close()
                try:
                    if _HAS_TRASH:
                        _send2trash(abs_path)
                    elif os.path.isdir(abs_path):
                        shutil.rmtree(abs_path)
                    else:
                        os.remove(abs_path)
                except Exception as ex:
                    ui.notify(f'删除失败：{ex}', type='negative')
                    return
                c = state.get('clip')
                if c:
                    keep = [p for p in c['paths'] if p != rel and not p.startswith(rel + '/')]
                    state['clip'] = {'op': c['op'], 'paths': keep} if keep else None
                    _ctx_sync_clip()
                if kind == 'folder' and _ctx_current_dir_broken(rel):
                    state['current_dir'] = ''
                load_mp3_files()
                render_list.refresh()
                render_editor.refresh()
                ui.notify('已删除到回收站' if _HAS_TRASH else '已删除', type='positive')

            ui.button('删除', on_click=do_delete).props('unelevated color=negative no-caps')
    dlg.open()


async def _ctx_props_dialog(kind, rel):
    if kind == 'folder':
        abs_dir = _ctx_abs(rel)
        if not os.path.isdir(abs_dir):
            ui.notify('文件夹不存在', type='warning')
            return
        songs, subdirs, total, mtime = await run.io_bound(_dir_stats, abs_dir)
        rows = [
            ('名称', rel.rsplit('/', 1)[-1] if rel else '根目录（音乐库）'),
            ('类型', '文件夹'),
            ('位置', os.path.dirname(abs_dir)),
            ('包含歌曲', f'{songs} 首'),
            ('子文件夹', f'{subdirs} 个'),
            ('大小', _fmt_size(total)),
            ('修改时间', time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(mtime)) if mtime else '—'),
        ]
    else:
        abs_path = _ctx_abs(rel)
        if not os.path.isfile(abs_path):
            ui.notify('文件不存在', type='warning')
            return

        def read_info():
            st = os.stat(abs_path)
            return audio_tags.read_tags(abs_path), st

        tags, st = await run.io_bound(read_info)
        rows = [
            ('名称', os.path.basename(abs_path)),
            ('所在文件夹', rel.rsplit('/', 1)[0] if '/' in rel else '根目录'),
            ('格式', os.path.splitext(abs_path)[1].lstrip('.').upper() or '—'),
            ('大小', _fmt_size(st.st_size)),
            ('修改时间', time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(st.st_mtime))),
            ('标题', str(tags.get('title') or '—')),
            ('歌手', str(tags.get('artist') or '—')),
            ('专辑', str(tags.get('album') or '—')),
            ('风格', str(tags.get('genre') or '—')),
        ]
    with ui.dialog() as dlg, ui.card().classes('w-[480px] surface'):
        ui.label('属性').classes('panel-title')
        with ui.column().classes('w-full gap-1 mt-1'):
            for k, v in rows:
                with ui.row().classes('w-full items-start gap-3 no-wrap'):
                    ui.label(k).classes('text-xs text-gray-400 shrink-0 w-20')
                    ui.label(str(v) if str(v) else '—').classes('text-sm break-all')
        ui.button('关闭', on_click=dlg.close).classes('w-full mt-2').props('flat color=grey-7 no-caps')
    dlg.open()


async def handle_ctx_action(e):
    """右键菜单动作统一入口（kind: song/folder/area）。"""
    args = e.args if isinstance(e.args, dict) else {}
    kind = args.get('kind')
    action = args.get('action')
    rel = args.get('path') or ''

    if action == 'view':
        select_song(rel)
    elif action == 'play':
        select_song(rel)
        ui.run_javascript('window.__pb && window.__pb.playFile(' +
                          json.dumps(rel, ensure_ascii=False) + ');')
    elif action == 'explorer':
        if kind == 'song':
            subprocess.Popen('explorer /select,"' + os.path.normpath(_ctx_abs(rel)) + '"', shell=True)
        else:
            os.startfile(os.path.normpath(_ctx_abs(rel)))
    elif action == 'open':
        set_current_dir(rel)
    elif action in ('copy', 'cut'):
        if not rel:
            return
        state['clip'] = {'op': 'copy' if action == 'copy' else 'cut', 'paths': [rel]}
        _ctx_sync_clip()
        ui.notify(('已复制' if action == 'copy' else '已剪切') + '：' + rel.rsplit('/', 1)[-1] +
                  ('（右键列表空白处或其他文件夹粘贴）' if action != 'copy' else '（右键粘贴）'),
                  type='info')
    elif action == 'paste':
        await _ctx_paste(rel if kind == 'folder' else (state.get('current_dir') or ''))
    elif action == 'rename':
        _ctx_rename_dialog(kind, rel)
    elif action == 'delete':
        await _ctx_delete_dialog(kind, rel)
    elif action == 'props':
        await _ctx_props_dialog(kind, rel)
    elif action == 'props_here':
        await _ctx_props_dialog('folder', state.get('current_dir') or '')
    elif action == 'refresh':
        await refresh_list()
    elif action == 'new_folder':
        _ctx_new_folder_dialog()
    elif action == 'change_dir':
        await select_folder()


@ui.refreshable
def render_list():
    vm = current_view()
    vis = visible_files()
    subs = direct_subdirs()
    if not state['mp3_files']:
        ui.label('当前读取范围没有音乐文件；可在左侧「读取选项」里开启子文件夹').classes('text-sm text-gray-400 mt-4 px-2')
        update_library_scan()
        return

    if browsing_folders():
        d = state.get('current_dir') or ''
        parts = d.split('/') if d else []
        with ui.column().classes('w-full gap-0 folder-section'):
            with ui.row().classes('w-full items-center gap-1 px-3 py-1 folder-bar no-select'):
                if d:
                    ui.button(icon='arrow_back', on_click=lambda: set_current_dir(d.rpartition('/')[0])).props(
                        'flat dense round color=primary size=sm').tooltip('返回上一级')
                ui.icon('folder_open').classes('text-base shrink-0')
                with ui.row().classes('items-center gap-1 flex-1 min-w-0 flex-wrap'):
                    ui.button('根目录', on_click=lambda: set_current_dir('')).props(
                        'flat dense no-caps color=primary size=sm')
                    for i, part in enumerate(parts):
                        ui.icon('chevron_right').classes('text-xs shrink-0')
                        prefix = '/'.join(parts[:i + 1])
                        ui.button(part, on_click=lambda _, p=prefix: set_current_dir(p)).props(
                            'flat dense no-caps color=primary size=sm')
                ui.label(f'{len(vis)} 首 · {len(subs)} 个文件夹').classes('text-xs shrink-0')
            if vm != 'songs':
                if subs:
                    with ui.column().classes('w-full folder-list'):
                        for name in subs:
                            sub_rel = join_rel(d, name)
                            cnt = dir_song_count(sub_rel)
                            with ui.row().classes('folder-card w-full no-wrap no-select').props(
                                    f'data-path="{sub_rel}"').on(
                                    'click', lambda _, r=sub_rel: set_current_dir(r)):
                                ui.icon('folder').classes('text-lg shrink-0')
                                ui.label(name).classes('text-sm font-medium truncate flex-1')
                                ui.label(f'{cnt} 首').classes('text-xs shrink-0')
                                ui.icon('chevron_right').classes('text-base shrink-0')
                elif vm == 'folders':
                    ui.label('这个文件夹里没有子文件夹').classes('text-sm text-gray-400 px-3 py-3')
        if vm == 'both' and subs:
            ui.element('div').classes('folder-music-gap')

    if vm != 'folders':
        with ui.column().classes('w-full article-list song-list' + (' compact-list' if state['compact'] else '')) as container:
            if vis:
                for file in vis:
                    ui.html(song_card_html(file, file in state['checked_files']), sanitize=False).classes(
                        'song-card w-full no-select min-w-0 overflow-hidden ' + song_kind(file)
                        + (' selected-card' if file == state['selected_file'] else ''))
            elif browsing_folders() and subs:
                ui.label('这个文件夹里没有直属音频，点上面的子文件夹继续查看').classes('text-sm text-gray-400 mt-4 px-3')
        container.make_sortable(animation=0.3, ghost_class='sortable-ghost', on_end=on_sort_end)
    _ctx_sync_clip()
    update_library_scan()

@ui.refreshable
def render_editor():
    if not state['selected_file']:
        ui.label('在左侧列表选择一首歌曲，这里会显示可编辑的标签、封面与歌词。').classes('text-sm text-gray-400 mt-6 px-2 leading-relaxed')
        return

    file_path, audio = get_current_audio()
    title = audio.get('title', '')
    artist = audio.get('artist', '')
    album = audio.get('album', '')
    genre = audio.get('genre', '')

    ui.label('正在编辑').classes('sidebar-label')
    ui.label(state['selected_file']).classes('text-xs text-gray-500 break-all mb-3')

    img_data, cover_mime = audio_tags.get_cover(file_path)
    if img_data:
        b64_img = base64.b64encode(img_data).decode('utf-8')
        mime = cover_mime or 'image/jpeg'
        img_src = f'data:{mime};base64,{b64_img}'

        with ui.dialog() as dialog, ui.card().classes('p-4 surface items-center'):
            ui.image(img_src).classes('max-w-[80vw] max-h-[70vh] object-contain rounded')
            with ui.row().classes('w-full justify-center mt-4 gap-2'):
                ui.button('复制图片', on_click=lambda: [dialog.close(), copy_image_to_windows_clipboard(img_data)]).props('unelevated color=primary')
                ui.button('关闭', on_click=dialog.close).props('flat color=grey-7')

        cover_style = f'width:{int(state["cover_size"])}px;height:{int(state["cover_size"])}px'
        img_element = ui.image(img_src).classes('cover-preview shrink-0 aspect-square object-cover rounded mb-2 cursor-pointer hover:opacity-80 transition-opacity').style(cover_style)
        img_element.on('click', dialog.open)
        with img_element:
            with ui.context_menu():
                ui.menu_item('复制图片', on_click=lambda: copy_image_to_windows_clipboard(img_data))

        with ui.column().classes('w-full mb-4 gap-1'):
            ui.button('标准化此封面（转正方形 JPEG）', on_click=standardize_current_cover).classes('w-full justify-start').props('flat color=primary no-caps')
            ui.button('复制封面', on_click=lambda: copy_image_to_windows_clipboard(img_data)).classes('w-full justify-start').props('flat color=primary no-caps')
            ui.button('在线搜索专辑封面', on_click=open_cover_dialog).classes('w-full justify-start').props('flat color=primary no-caps')
    else:
        cover_style = f'width:{int(state["cover_size"])}px;height:{int(state["cover_size"])}px'
        ui.label('暂无封面').classes('cover-placeholder shrink-0 flex items-center justify-center text-gray-400 rounded mb-3 border border-dashed text-xs').style(cover_style)
        ui.button('在线搜索专辑封面', on_click=open_cover_dialog).classes('w-full mb-4 justify-start').props('flat color=primary no-caps')

    title_input = ui.input('标题', value=str(title)).classes('w-full mb-1').props('outlined dense')
    artist_input = ui.input('歌手', value=str(artist)).classes('w-full mb-1').props('outlined dense')
    album_input = ui.input('专辑', value=str(album)).classes('w-full mb-1').props('outlined dense')
    genre_input = ui.input('风格 (Genre)', value=str(genre)).classes('w-full mb-4').props('outlined dense')

    ui.button('保存标签修改', on_click=lambda: save_single_tags(title_input.value, artist_input.value, album_input.value, genre_input.value)).classes('w-full mb-2').props('unelevated color=primary no-caps')
    ui.button('在线搜索歌词（预览 / 生成 .lrc）', on_click=open_lyric_dialog).classes('w-full mb-6').props('outline color=primary no-caps')

    ui.label('替换专辑封面').classes('sidebar-label mb-2')
    with ui.upload(on_upload=handle_upload, auto_upload=True, multiple=False).props('accept=".jpg,.jpeg,.png"').classes('w-full border border-dashed border-gray-300 rounded surface p-3') as uploader:
        with uploader.add_slot('default'):
            with ui.column().classes('items-center justify-center w-full gap-2'):
                ui.icon('cloud_upload', size='1.5rem').classes('text-gray-400')
                ui.label('拖拽、Ctrl+V 粘贴图片至此').classes('text-gray-500 text-xs')
                ui.button('上传图片', on_click=lambda: uploader.run_method('pickFiles')).props('outline color=primary no-caps dense')

# ================= 音乐库读取选项 =================
def read_options_summary():
    if state.get('read_subfolders', True):
        depth = dict(READ_DEPTH_OPTIONS).get(int(state.get('read_depth') or 0), '全部层级')
        scope = '含子文件夹' + ('' if depth == '全部层级' else f'（{depth}）')
    else:
        scope = '仅当前文件夹'
    return (scope + ' · ' + dict(READ_SORT_OPTIONS).get(state.get('read_sort') or 'name', '文件名（自然排序）')
            + (' · 文件夹逐级浏览' if browsing_folders() else ''))

def open_read_options():
    with ui.dialog() as dialog, ui.card().classes(
            'w-[620px] max-w-[94vw] surface rounded-2xl shadow-2xl p-0 overflow-hidden').props('flat'):
        with ui.row().classes('w-full items-center justify-between px-5 py-3 border-b border-gray-200'):
            ui.label('读取选项').classes('text-xl font-bold text-gray-800')
            ui.button(icon='close', on_click=dialog.close).props('flat round dense color=grey-7')
        with ui.column().classes('w-full p-5 gap-4'):
            ui.label('控制音乐库如何扫描文件夹里的音乐文件（mp3 / flac / m4a / wav / ogg / opus 等）；保存后立即按新选项重新读取。').classes('setting-desc')

            def _row(title, desc):
                with ui.column().classes('gap-0 min-w-0 flex-1'):
                    ui.label(title).classes('text-sm font-medium text-gray-800')
                    ui.label(desc).classes('setting-desc')

            with ui.row().classes('w-full items-center gap-3 flex-nowrap'):
                _row('包含子文件夹', '递归读取子文件夹里的音乐文件；重命名、歌词与封面都会留在各自目录')
                sub_sw = ui.switch(value=bool(state.get('read_subfolders', True))).props('color=primary')
            depth_sel = ui.select(dict(READ_DEPTH_OPTIONS), value=int(state.get('read_depth') or 0),
                                  label='子文件夹层级').classes('w-full').props('outlined dense')
            depth_sel.bind_enabled_from(sub_sw, 'value')
            sort_sel = ui.select(dict(READ_SORT_OPTIONS), value=state.get('read_sort') or 'name',
                                 label='排序方式').classes('w-full').props('outlined dense')
            with ui.row().classes('w-full items-center gap-3 flex-nowrap'):
                _row('忽略隐藏文件', '跳过以 . 开头的文件和文件夹，以及程序自己的临时文件')
                hidden_sw = ui.switch(value=bool(state.get('read_ignore_hidden', True))).props('color=primary')
            with ui.row().classes('w-full items-center gap-3 flex-nowrap'):
                _row('列表中显示子文件夹', '平铺显示时，子文件夹曲目在歌名前显示所在目录，例如「专辑A/01. 歌名.mp3」')
                folder_sw = ui.switch(value=bool(state.get('read_show_folder', True))).props('color=primary')
            with ui.row().classes('w-full items-center gap-3 flex-nowrap'):
                _row('按文件夹逐级浏览', '在列表顶部显示子文件夹卡片，点开进入目录查看里面的歌曲；关闭则所有曲目平铺显示')
                browse_sw = ui.switch(value=bool(state.get('folder_browse', True))).props('color=primary')
            browse_sw.bind_enabled_from(sub_sw, 'value')
            folder_sw.bind_enabled_from(browse_sw, 'value', lambda v: not v)

            def save_options():
                state['read_subfolders'] = bool(sub_sw.value)
                state['read_depth'] = int(depth_sel.value or 0)
                state['read_sort'] = sort_sel.value or 'name'
                state['read_ignore_hidden'] = bool(hidden_sw.value)
                state['read_show_folder'] = bool(folder_sw.value)
                state['folder_browse'] = bool(browse_sw.value) and bool(sub_sw.value)
                if not state['folder_browse']:
                    state['current_dir'] = ''
                save_layout()
                dialog.close()
                load_mp3_files(keep_current_order=False)
                render_list.refresh()
                render_editor.refresh()
                if ui_refs.get('read_summary') is not None:
                    ui_refs['read_summary'].set_text(read_options_summary())
                if ui_refs.get('view_toggle') is not None:
                    ui_refs['view_toggle'].set_enabled(state['folder_browse'])
                if ui_refs.get('path_label') is not None:
                    ui_refs['path_label'].set_text(state['folder_path'])
                ui.notify(f'读取选项已保存：{load_summary_text()}', type='positive')

            with ui.row().classes('w-full justify-end gap-2 pt-1'):
                ui.button('取消', on_click=dialog.close).props('flat color=grey-7 no-caps')
                ui.button('保存并重新读取', on_click=save_options).props('unelevated color=primary no-caps')
    dialog.open()

# ================= 设置（常规 / 个性化） =================
def pick_directory(initial, title):
    import tkinter as tk
    from tkinter import filedialog
    root = tk.Tk()
    root.withdraw()
    try:
        root.attributes('-topmost', True)
        folder = filedialog.askdirectory(title=title, initialdir=initial if initial and os.path.isdir(initial) else None)
    finally:
        root.destroy()
    return folder.replace('/', '\\') if folder else None

def migrate_config_dir(new_dir):
    global CONFIG_FILE, CONFIG_DIR
    new_dir = os.path.abspath(new_dir)
    new_file = os.path.join(new_dir, 'layout.json')
    old_file = CONFIG_FILE
    created = False
    try:
        os.makedirs(new_dir, exist_ok=True)
        if os.path.isdir(CONFIG_DIR) and os.path.samefile(new_dir, CONFIG_DIR):
            return save_layout()
        if os.path.lexists(new_file):
            raise FileExistsError(f'目标已存在 {new_file}，请选择其他目录以免覆盖')
        _write_layout(new_file, new_dir)
        created = True
        if os.path.samefile(new_dir, APP_DIR):
            try:
                os.remove(CONFIG_POINTER)
            except FileNotFoundError:
                pass
        else:
            _atomic_write_text(CONFIG_POINTER, new_dir)
    except (OSError, TypeError, ValueError) as ex:
        if created:
            try:
                os.remove(new_file)
            except OSError as cleanup_error:
                log_error(f'清理未生效的配置失败 {new_file}: {cleanup_error}')
        ui.notify(f'更改配置位置失败: {ex}', type='negative')
        return False

    # 只有新文件和启动位置都已写入，才能切换运行状态、清理旧文件。
    CONFIG_DIR, CONFIG_FILE = new_dir, new_file
    state['config_dir'] = new_dir
    try:
        os.remove(old_file)
    except FileNotFoundError:
        pass
    except OSError as ex:
        log_error(f'配置已迁移，旧文件未能清理 {old_file}: {ex}')
        ui.notify(f'配置已迁移，旧文件仍保留在 {old_file}', type='warning')
    return True

def set_default_music_dir(folder):
    state['default_music_dir'] = folder
    _switch_music_folder(folder)
    save_layout()
    load_mp3_files()
    if ui_refs.get('path_label') is not None:
        ui_refs['path_label'].set_text(folder)
    render_list.refresh()
    render_editor.refresh()

def _palette_card_inner(pid, custom_color='#e63946', custom_mode='light'):
    """调色盘卡片的内部 HTML：一张迷你播放器缩略图 + 名称。"""
    if pid == palette.CUSTOM_ID:
        color = custom_color if palette.is_valid_hex(custom_color) else palette.DEFAULT_ACCENT
        h, s, l = palette.hex_to_hls(color)
        swatches = [palette.hls_to_hex(h, 58, 86), palette.hls_to_hex(h + 70, 56, 82),
                    palette.hls_to_hex(h + 185, 52, 84), palette.hls_to_hex(h, 64, 60)]
        sw_html = ''.join(f'<span style="background:{c}"></span>' for c in swatches)
        return ('<div class="palette-thumb"><div class="pt-swatches">' + sw_html + '</div></div>'
                '<div class="palette-name">自选颜色</div>')
    entry = palette.PALETTE_BY_ID.get(pid)
    pc = palette.preview_colors(pid, custom_color, custom_mode)
    name = entry['name'] if entry else ''
    if pc.get('mode') == 'auto':
        bg = 'linear-gradient(135deg, #f7f6f3 0%, #f7f6f3 50%, #191918 50%, #191918 100%)'
        page, hair = 'rgba(255,255,255,.78)', 'rgba(130,130,130,.35)'
        ink, soft, accent = '#37352f', '#e9e7e4', palette.DEFAULT_ACCENT
    else:
        bg, page, ink = pc['paper'], pc['page'], pc['ink']
        soft, hair, accent = pc['ink_soft'], pc['hairline'], pc['accent']
    grad = entry.get('gradient') if entry else None
    if grad:
        # CoolHue 渐变配色：缩略图右下方透出渐变起色，强调点 / 强调线用原始渐变
        accent_mark = f'linear-gradient(135deg, {grad[0]}, {grad[1]})'
        bg = f'linear-gradient(135deg, {bg} 0%, {bg} 52%, {grad[0]} 175%)'
    else:
        accent_mark = accent
    return (
        f'<div class="palette-thumb" style="background:{bg};border-color:{hair}">'
        f'<div class="pt-top"><span class="pt-dot" style="background:{accent_mark}"></span>'
        f'<span class="pt-bar" style="background:{soft}"></span></div>'
        f'<div class="pt-row">'
        f'<div class="pt-card" style="background:{page};border:1px solid {hair}"></div>'
        f'<div class="pt-lines"><i style="background:{ink};width:84%"></i>'
        f'<i style="background:{soft};width:62%"></i>'
        f'<i style="background:{accent_mark};width:36%"></i></div>'
        f'</div></div>'
        f'<div class="palette-name">{html.escape(name)}</div>'
    )

def on_palette_custom(e):
    """自选颜色取色器：拖动时只实时预览，松手（persist）才写入配置。"""
    args = e.args or {}
    color = args.get('color')
    if not palette.is_valid_hex(color):
        return
    sync_palette_state(palette.CUSTOM_ID, custom_color=color)
    if args.get('persist'):
        save_layout()
    apply_theme_to_page()

def on_palette_custom_mode(e):
    """自选颜色的明暗切换。"""
    mode = (e.args or {}).get('mode')
    if mode not in ('light', 'dark'):
        return
    sync_palette_state(palette.CUSTOM_ID, custom_mode=mode)
    save_layout()
    apply_theme_to_page()

# ================= 异常兜底与关于 / 诊断 =================
def format_exception_text(ex):
    return ''.join(traceback.format_exception(type(ex), ex, ex.__traceback__))

def handle_ui_exception(ex):
    """界面操作里的未捕获异常：写 error.log，并弹出可复制的错误详情。"""
    text = format_exception_text(ex)
    log_error(text)
    try:
        with ui.dialog() as dlg, ui.card().classes('w-[680px] max-w-[94vw] surface rounded-2xl p-5 gap-3').props('flat'):
            ui.label('操作出错了').classes('text-lg font-bold text-gray-800')
            ui.label(f'{type(ex).__name__}: {ex}').classes('text-sm text-red-600 break-all')
            ui.label('详情已写入 error.log，可复制发给开发者排查。').classes('setting-desc')
            with ui.scroll_area().classes('w-full h-[220px] rounded border border-gray-200 bg-gray-50 p-2'):
                ui.label(text).classes('text-xs font-mono whitespace-pre-wrap break-all text-gray-700')
            with ui.row().classes('w-full justify-end gap-2'):
                ui.button('复制详情', on_click=lambda: copy_text_to_clipboard(text, '错误详情已复制')).props(
                    'outline color=primary no-caps')
                ui.button('关闭', on_click=dlg.close).props('flat color=grey-7 no-caps')
        dlg.open()
    except Exception:
        pass

def _webview2_info():
    """检测系统是否安装了 WebView2 运行时，返回 (是否安装, 版本)。"""
    try:
        import winreg
        key_path = r'SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}'
        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            try:
                with winreg.OpenKey(hive, key_path) as k:
                    pv, _ = winreg.QueryValueEx(k, 'pv')
                    if pv and pv != '0.0.0.0':
                        return True, str(pv)
            except OSError:
                continue
    except Exception:
        pass
    try:
        base = os.path.join(os.environ.get('ProgramFiles(x86)', r'C:/Program Files (x86)'),
                            'Microsoft', 'EdgeWebView', 'Application')
        if os.path.isdir(base):
            vers = sorted(os.listdir(base), reverse=True)
            if vers:
                return True, vers[0]
    except Exception:
        pass
    return False, ''

def _diag_info_text():
    lines = [f'MP3 管理器 {APP_VERSION}', f'Python {sys.version.split()[0]}']
    try:
        import nicegui
        lines.append(f'NiceGUI {nicegui.__version__}')
    except Exception:
        pass
    try:
        import converter as _C
        ff = _C.find_ffmpeg()
        lines.append(f'ffmpeg: {ff}' + (f' ({os.path.getsize(ff) / 1048576:.1f} MB)' if ff and os.path.exists(ff) else ''))
    except Exception as ex:
        lines.append(f'ffmpeg 检测失败: {ex}')
    ok, ver = _webview2_info()
    lines.append('WebView2: ' + (f'已安装 {ver}' if ok else '未检测到'))
    lines.append(f'音乐目录: {state.get("folder_path")}')
    lines.append(f'配置目录: {CONFIG_DIR}')
    lines.append(f'曲目数: {len(state.get("mp3_files") or [])}')
    try:
        if os.path.exists(ERROR_LOG_FILE):
            with open(ERROR_LOG_FILE, 'r', encoding='utf-8', errors='replace') as f:
                tail = f.read()[-1200:]
            lines.append('--- error.log 末尾 ---')
            lines.append(tail)
    except Exception:
        pass
    return '\n'.join(lines)

def _build_about_panel():
    """设置 - 关于与诊断。"""
    try:
        import nicegui
        ng_ver = nicegui.__version__
    except Exception:
        ng_ver = '—'
    ff_path = ''
    try:
        import converter as _C
        ff_path = _C.find_ffmpeg() or ''
    except Exception:
        pass
    ff_size = f'（{os.path.getsize(ff_path) / 1048576:.1f} MB）' if ff_path and os.path.exists(ff_path) else ''
    wv_ok, wv_ver = _webview2_info()
    log_box = {'label': None}

    def refresh_log_label():
        try:
            if os.path.exists(ERROR_LOG_FILE):
                st = os.stat(ERROR_LOG_FILE)
                text = f'{ERROR_LOG_FILE} · {st.st_size / 1024:.1f} KB · 更新于 {time.strftime("%m-%d %H:%M", time.localtime(st.st_mtime))}'
            else:
                text = f'{ERROR_LOG_FILE} · 暂无错误日志'
        except Exception:
            text = '日志状态读取失败'
        if log_box['label'] is not None:
            log_box['label'].set_text(text)

    ui.label('版本信息').classes('settings-section-title')
    for label, val in (
            ('应用版本', APP_VERSION),
            ('运行环境', f'Python {sys.version.split()[0]} · NiceGUI {ng_ver}'),
            ('转码内核', f'{ff_path}{ff_size}' if ff_path else '未找到 ffmpeg.exe'),
            ('WebView2 运行时', f'已安装 {wv_ver}' if wv_ok else '未检测到（可能影响页面显示，建议安装 Microsoft Edge WebView2 Runtime）'),
    ):
        with ui.row().classes('w-full items-start justify-between gap-4'):
            ui.label(label).classes('text-sm font-medium text-gray-800 shrink-0')
            ui.label(val).classes('text-xs text-gray-500 break-all text-right')

    ui.separator().classes('opacity-60')
    ui.label('错误日志').classes('settings-section-title')
    log_box['label'] = ui.label('').classes('text-xs text-gray-500 break-all')
    refresh_log_label()
    with ui.row().classes('w-full gap-2 flex-wrap'):
        def open_log():
            if os.path.exists(ERROR_LOG_FILE):
                try:
                    os.startfile(ERROR_LOG_FILE)
                except Exception as ex:
                    ui.notify(f'打开失败: {ex}', type='negative')
            else:
                ui.notify('暂无错误日志', type='info')

        def clear_log():
            try:
                if os.path.exists(ERROR_LOG_FILE):
                    os.remove(ERROR_LOG_FILE)
                refresh_log_label()
                ui.notify('错误日志已清空', type='positive')
            except Exception as ex:
                ui.notify(f'清空失败: {ex}', type='negative')

        ui.button('打开日志', icon='description', on_click=open_log).props('outline color=primary no-caps dense')
        ui.button('清空日志', icon='delete_sweep', on_click=clear_log).props('outline color=primary no-caps dense')
        ui.button('复制诊断信息', icon='content_copy', on_click=lambda: copy_text_to_clipboard(_diag_info_text(), '诊断信息已复制')).props(
            'outline color=primary no-caps dense')

    ui.separator().classes('opacity-60')
    ui.label('维护').classes('settings-section-title')
    ui.label('清理工具箱预览 / 临时处理文件，以及软件目录下的缓存文件；不会删除音乐和配置。').classes('setting-desc')

    def cleanup_temp():
        import shutil
        freed, removed = 0, 0
        targets = []
        try:
            import toolbox_page
            targets += [toolbox_page.PREVIEW_DIR, toolbox_page.WORK_DIR]
        except Exception:
            pass
        targets.append(os.path.join(APP_DIR, '__pycache__'))
        for path in targets:
            if not path or not os.path.isdir(path):
                continue
            try:
                for root, _dirs, files in os.walk(path):
                    for fn in files:
                        try:
                            freed += os.path.getsize(os.path.join(root, fn))
                        except OSError:
                            pass
                shutil.rmtree(path, ignore_errors=True)
                removed += 1
            except Exception:
                pass
        try:
            os.makedirs(targets[0], exist_ok=True) if targets and targets[0] else None
        except Exception:
            pass
        ui.notify(f'已清理 {removed} 个临时目录，释放 {freed / 1048576:.1f} MB', type='positive')

    with ui.row().classes('w-full gap-2 flex-wrap'):
        ui.button('清理临时文件', icon='cleaning_services', on_click=cleanup_temp).props('outline color=primary no-caps dense')
        ui.button('打开程序目录', icon='folder_open', on_click=lambda: os.startfile(APP_DIR)).props('outline color=primary no-caps dense')
        ui.button('打开配置目录', icon='folder_open', on_click=lambda: os.startfile(CONFIG_DIR)).props('outline color=primary no-caps dense')

def open_settings_dialog():
    def switch_tab(name):
        for k, panel in tabs.items():
            panel.set_visibility(k == name)
        ui.run_javascript(
            "document.querySelectorAll('.settings-nav-item').forEach(el => el.classList.toggle('active', el.dataset.tab === "
            + json.dumps(name) + "));")

    with ui.dialog() as dialog, ui.card().classes(
            'w-[760px] max-w-[94vw] h-[660px] max-h-[88vh] surface rounded-2xl shadow-2xl p-0 overflow-hidden').props('flat'):
        with ui.row().classes('w-full items-center justify-between px-5 py-3 border-b border-gray-200'):
            ui.label('设置').classes('text-xl font-bold text-gray-800')
            ui.button(icon='close', on_click=dialog.close).props('flat round dense color=grey-7')
        with ui.row().classes('w-full gap-0 items-stretch flex-nowrap flex-1 min-h-0'):
            with ui.column().classes('w-40 shrink-0 p-3 gap-1 settings-nav overflow-y-auto'):
                for tab_key, tab_icon, tab_label in (('general', 'tune', '常规'), ('personal', 'palette', '个性化'), ('about', 'info', '关于与诊断')):
                    with ui.element('div').classes(
                            'settings-nav-item' + (' active' if tab_key == 'general' else '')).props(
                            f'data-tab="{tab_key}"').on('click', lambda _, k=tab_key: switch_tab(k)):
                        ui.icon(tab_icon).classes('text-base')
                        ui.label(tab_label).classes('text-sm')

            with ui.column().classes('flex-1 min-w-0 min-h-0 p-6 gap-5 overflow-y-auto'):
                # ---------- 常规 ----------
                general = ui.column().classes('w-full gap-4')
                with general:
                    ui.label('显示').classes('settings-section-title')
                    with ui.row().classes('w-full items-center justify-between gap-4'):
                        with ui.column().classes('gap-0.5 min-w-0'):
                            ui.label('字体大小').classes('text-sm font-medium text-gray-800')
                            ui.label('整体缩放界面文字与控件，拖动实时生效').classes('setting-desc')
                        with ui.row().classes('items-center gap-3 shrink-0'):
                            size_label = ui.label(f'{int(state["font_scale"])}%').classes('text-xs text-gray-500 w-9 text-right')

                            def on_font(e):
                                v = int(e.value or 100)
                                state['font_scale'] = v
                                size_label.set_text(f'{v}%')
                                save_layout()
                                ui.run_javascript(f'applyFontScale({v});')

                            ui.slider(min=85, max=125, step=5, value=int(state['font_scale']),
                                      on_change=on_font).classes('w-36')
                    ui.label('预览文字：Music 音乐管理 · 歌词与封面').classes('text-sm text-gray-700')

                    ui.separator().classes('opacity-60')
                    ui.label('文件与目录').classes('settings-section-title')

                    with ui.column().classes('w-full gap-2'):
                        with ui.row().classes('w-full items-center justify-between gap-4'):
                            with ui.column().classes('gap-0.5 min-w-0'):
                                ui.label('默认读取音乐位置').classes('text-sm font-medium text-gray-800')
                                ui.label('启动软件时自动加载的音乐文件夹').classes('setting-desc')
                            ui.button('选择文件夹', on_click=lambda: pick_music()).props('flat dense color=primary').classes('shrink-0')
                        music_label = ui.label(state['default_music_dir']).classes(
                            'text-xs text-gray-400 break-all bg-gray-50 rounded-lg px-3 py-2 border border-gray-200 w-full')

                        async def pick_music():
                            folder = await run.io_bound(pick_directory, state['default_music_dir'], '选择默认读取的音乐文件夹')
                            if folder:
                                set_default_music_dir(folder)
                                music_label.set_text(folder)
                                ui.notify('默认读取位置已更新并立即生效', type='positive')

                    with ui.column().classes('w-full gap-2'):
                        with ui.row().classes('w-full items-center justify-between gap-4'):
                            with ui.column().classes('gap-0.5 min-w-0'):
                                ui.label('默认配置位置').classes('text-sm font-medium text-gray-800')
                                ui.label('layout.json（界面布局与设置）的保存目录').classes('setting-desc')
                            ui.button('更改目录', on_click=lambda: pick_cfg()).props('flat dense color=primary').classes('shrink-0')
                        cfg_label = ui.label(CONFIG_DIR).classes(
                            'text-xs text-gray-400 break-all bg-gray-50 rounded-lg px-3 py-2 border border-gray-200 w-full')

                        async def pick_cfg():
                            folder = await run.io_bound(pick_directory, CONFIG_DIR, '选择配置保存目录')
                            if folder and migrate_config_dir(folder):
                                cfg_label.set_text(folder)
                                ui.notify('配置位置已迁移，重启后依然有效', type='positive')

                # ---------- 个性化：调色盘 ----------
                personal = ui.column().classes('w-full gap-4')
                with personal:
                    ui.label('调色盘').classes('settings-section-title')
                    ui.label('选一套配色，整页底色、卡片、文字与强调色一起换；也可以自己取色。').classes('setting-desc')

                    # 顶部预览：迷你窗口用当前 CSS 变量着色，切换时实时跟着变
                    with ui.element('div').classes('palette-stage'):
                        ui.html('''
<div class="ps-window">
  <div class="ps-bar"><span class="ps-dot"></span><i></i><i></i></div>
  <div class="ps-body">
    <div class="ps-side"><i></i><i></i><i></i><i></i></div>
    <div class="ps-main">
      <div class="ps-cover"></div>
      <div class="ps-meta"><i></i><i></i></div>
    </div>
  </div>
</div>''', sanitize=False).classes('contents')
                        with ui.column().classes('palette-caption'):
                            ui.html('<b>当前配色：<span id="paletteNowName"></span></b>', sanitize=False)
                            ui.label('点击下面的配色卡片立即生效，会自动记住你的选择').classes('setting-desc')

                    def choose_palette(pid, mode=None):
                        if pid == palette.CUSTOM_ID:
                            sync_palette_state(palette.CUSTOM_ID, custom_mode=mode or state.get('custom_mode') or 'light')
                        else:
                            sync_palette_state(pid)
                        save_layout()
                        apply_theme_to_page()

                    def _add_palette_card(pid, active, mode=None, display_name=None):
                        el = ui.html(_palette_card_inner(pid, state['custom_color'], state['custom_mode']), sanitize=False)
                        el.classes('palette-card' + (' active' if active else ''))
                        nm = display_name or (palette.PALETTE_BY_ID[pid]['name'] if pid != palette.CUSTOM_ID else '自选颜色')
                        el.props(f'data-palette="{pid}" data-name="{nm}"' + (f' data-mode="{mode}"' if mode else ''))
                        el.on('click', lambda _, p=pid, m=mode: choose_palette(p, m))

                    for grp in palette.PRESET_GROUPS:
                        gkey, gname, gdesc = grp['id'], grp['name'], grp['desc']
                        with ui.element('div').classes('palette-group'):
                            with ui.row().classes('palette-group-head'):
                                ui.label(gname).classes('palette-group-name')
                                ui.label(gdesc).classes('palette-group-desc')
                            grid_cls = 'palette-grid' + (f' palette-grid-{grp["cols"]}' if grp.get('cols', 4) != 4 else '')
                            with ui.element('div').classes(grid_cls):
                                for entry in palette.PALETTES:
                                    if (entry.get('group') or entry['mode']) != gkey:
                                        continue
                                    _add_palette_card(entry['id'], state['palette'] == entry['id'])
                                # 浅色/深色两组末尾各放一张「自选颜色」，点它就用该组的明暗风格生成自选配色
                                if gkey in ('light', 'dark'):
                                    _add_palette_card(
                                        palette.CUSTOM_ID,
                                        state['palette'] == palette.CUSTOM_ID and state['custom_mode'] == gkey,
                                        mode=gkey, display_name='自选颜色')

                    # 自选颜色面板：只有选中「自选颜色」时才显示
                    with ui.column().classes('custom-panel').props('id=custom-panel') as custom_panel:
                        with ui.row().classes('w-full items-center gap-3 flex-nowrap'):
                            ui.html(
                                f'<input type="color" id="customColorInput" class="custom-color-input" '
                                f'value="{state["custom_color"]}" />', sanitize=False)
                            with ui.column().classes('gap-0 min-w-0'):
                                ui.label('自选颜色').classes('text-sm font-medium text-gray-800')
                                ui.label('点色块取色，整页底色与强调色会跟着一起变').classes('setting-desc')
                            ui.space()
                            ui.html('<span class="custom-mode-group">'
                                    '<button type="button" class="custom-mode-btn" data-mode="light">浅色</button>'
                                    '<button type="button" class="custom-mode-btn" data-mode="dark">深色</button>'
                                    '</span>', sanitize=False)
                    if state['palette'] != palette.CUSTOM_ID:
                        # 初始隐藏；之后由 JS 的 applyTheme 按是否选中「自选颜色」切换显示
                        custom_panel.style('display: none')

                # ---------- 关于与诊断 ----------
                about = ui.column().classes('w-full gap-4')
                with about:
                    _build_about_panel()

                tabs = {'general': general, 'personal': personal, 'about': about}
                personal.set_visibility(False)
                about.set_visibility(False)

    dialog.open()
    apply_theme_to_page()

# ================= 界面尺寸调整与持久化 =================
ui_refs = {}  # 跨函数共享的界面元素引用（打包成 root() 后仍可访问）

def update_library_scan():
    """同步音乐库顶部 Scan Row 的四个概览项。"""
    ls = ui_refs.get('lib_scan') or {}
    if not ls:
        return
    try:
        ls['count'].set_text(f"{len(state['mp3_files'])} 首")
        ls['checked'].set_text(f"{len(state['checked_files'])} 首")
        ls['editing'].set_text(state['selected_file'] or '未选择')
        folder = os.path.basename(state['folder_path'].rstrip('\\/')) or state['folder_path']
        ls['folder'].set_text(folder)
    except Exception:
        pass

def on_sidebar_change(e):
    if e.value is not None:
        state['sidebar'] = float(e.value)
        save_layout()

def on_split_change(e):
    if e.value is not None:
        state['split'] = float(e.value)
        save_layout()

def on_cover_size_change(e):
    v = int(e.value or DEFAULT_LAYOUT['cover_size'])
    state['cover_size'] = v
    ui_refs['cover_size_label'].set_text(f'{v}px')
    save_layout()
    ui.run_javascript(f'''
        document.querySelectorAll('.cover-preview, .cover-placeholder').forEach(el => {{
            el.style.width = '{v}px'; el.style.height = '{v}px';
        }});
    ''')

def toggle_compact():
    state['compact'] = not state['compact']
    ui_refs['compact_btn'].set_text('紧凑' if state['compact'] else '舒适')
    save_layout()
    ui.run_javascript(f'''
        document.querySelectorAll('.song-list').forEach(el =>
            el.classList.toggle('compact-list', {str(state['compact']).lower()}));
    ''')

def on_files_added(out_dir):
    """转换/下载写入当前音乐文件夹后，自动刷新歌曲列表。"""
    if not out_dir:
        return
    try:
        base = os.path.normcase(os.path.abspath(state['folder_path']))
        target = os.path.normcase(os.path.abspath(out_dir))
        same = target == base or target.startswith(base.rstrip('\\/') + os.sep)
    except Exception:
        same = False
    if not same:
        return
    try:
        load_mp3_files(keep_current_order=True)
        render_list.refresh()
        render_editor.refresh()
    except Exception:
        pass

# ================= 根页面布局 =================
def root():
    """页面构建入口：用 ui.run(root=root) 方式，打包成 exe 后无需重新执行脚本文件。"""
    _trace('root enter')
    ui.on_exception(handle_ui_exception)
    ui.on('pasted_image', handle_pasted_image)
    ui.on('song_check', lambda e: toggle_check(e.args['file'], e.args['checked']))
    ui.on('song_click', lambda e: select_song(e.args['file']))
    ui.on('ctx_action', handle_ctx_action)
    ui.on('palette_custom', on_palette_custom)
    ui.on('palette_custom_mode', on_palette_custom_mode)
    load_mp3_files()
    _trace(f'root files loaded: {len(state["mp3_files"])}')

    ctx = {'state': state, 'save_layout': save_layout, 'on_files_added': on_files_added}
    pages = {}

    with ui.column().classes('w-full gap-0 overflow-hidden p-0').style('height: 100vh'):
        # ---------- 顶部导航（Notion：纸面 + hairline，Ghost 选项卡） ----------
        with ui.row().classes('w-full items-center gap-1 px-6 py-2 surface nav-bar shrink-0').style(
                'min-height: 48px; flex-wrap: nowrap;'):
            ui.html(f'<img class="brand-logo" src="{_logo_data_uri()}" alt="">', sanitize=False)
            ui.label('MP3 管理器').classes('brand-title mr-3 whitespace-nowrap')
            nav_items = [
                ('library', 'library_music', '音乐库'),
                ('toolbox', 'tune', '音频工具箱'),
                ('search', 'search', '在线搜歌'),
            ]

            def switch_page(key):
                state['active_page'] = key
                for k, page in pages.items():
                    page.set_visibility(k == key)
                ui.run_javascript(
                    "document.querySelectorAll('.nav-tab').forEach(el => "
                    "el.classList.toggle('active', el.dataset.page === " + json.dumps(key) + "));")

            for key, icon, label in nav_items:
                with ui.element('div').classes('nav-tab' + (' active' if key == 'library' else '')).props(
                        'data-page="%s"' % key).on('click', lambda _, k=key: switch_page(k)):
                    ui.icon(icon)
                    ui.label(label)
            ui.space()
            ui.button(icon='settings', on_click=open_settings_dialog).props(
                'round flat dense color=primary size=sm').tooltip('设置')

        # ---------- 页面容器（F 型布局：顶横 → 中横 → 竖笔） ----------
        with ui.column().classes('w-full flex-1 min-h-0 app-main overflow-hidden'):
            for key, _, _ in nav_items:
                pages[key] = ui.column().classes('w-full h-full min-h-0 overflow-hidden gap-0')

            # 1) 音乐库
            with pages['library']:
                with ui.column().classes('w-full h-full min-h-0 gap-0 overflow-hidden'):
                    lib_scan = {}

                    def _render_lib_scan():
                        for skey, label, sub in (
                                ('count', 'LIBRARY', '当前读取范围内的曲目总数（支持 mp3 / flac / m4a / wav / ogg / opus 等，可在「读取选项」里开启子文件夹）'),
                                ('checked', 'SELECTED', '勾选后可批量修改专辑与风格'),
                                ('editing', 'EDITING', '正在右侧编辑的曲目'),
                                ('folder', 'FOLDER', '当前读取的音乐文件夹')):
                            with ui.column().classes('scan-item'):
                                ui.label(label).classes('scan-label')
                                lib_scan[skey] = ui.label('—').classes('scan-item-title')
                                ui.label(sub).classes('scan-item-sub')

                    extra_pages._page_header('音乐库', render=_render_lib_scan)
                    ui_refs['lib_scan'] = lib_scan

                    with ui.row().classes('w-full flex-1 min-h-0 gap-0 overflow-hidden'):
                        with ui.splitter(value=state['sidebar'], limits=(12, 30), on_change=on_sidebar_change).classes(
                                'flex-1 h-full min-w-0') as outer:
                            with outer.before:
                                with ui.card().classes('sidebar-card w-full h-full surface flex flex-col min-w-0 overflow-y-auto'):
                                    ui.label('音乐管理').classes('panel-title mb-3')
                                    ui.button('选择文件夹', on_click=select_folder).classes('w-full mb-1').props(
                                        'unelevated color=primary no-caps')
                                    ui.button('读取选项', icon='tune', on_click=open_read_options).classes(
                                        'w-full mb-1').props('outline color=primary no-caps')
                                    ui.button('刷新列表', on_click=refresh_list).classes('w-full mb-2').props(
                                        'outline color=primary no-caps')
                                    ui.label('当前路径').classes('sidebar-label mb-1')
                                    ui_refs['path_label'] = ui.label(state['folder_path']).classes(
                                        'text-xs text-gray-400 break-all mb-1')
                                    ui_refs['read_summary'] = ui.label(read_options_summary()).classes(
                                        'text-[11px] text-gray-400 leading-relaxed mb-4')
                                    ui.element('div').classes('scan-rule mb-3')
                                    ui.checkbox('拖拽后自动编号', value=state['auto_renumber'],
                                                on_change=lambda e: state.__setitem__('auto_renumber', e.value)).classes(
                                        'w-full sidebar-check').props('dense color=primary')
                                    ui.button('一键加序号', on_click=add_prefix).classes('w-full justify-start').props(
                                        'outline color=primary no-caps')
                                    ui.button('清除所有序号', on_click=clear_prefix).classes('w-full justify-start').props(
                                        'outline color=primary no-caps')
                                    ui.element('div').classes('scan-rule my-3')
                                    ui.button('批量修改标签', on_click=open_batch_edit_dialog).classes('w-full justify-start').props(
                                        'outline color=primary no-caps')
                                    ui.button('批量标准化所有封面', on_click=batch_standardize_covers).classes('w-full justify-start').props(
                                        'outline color=primary no-caps')
                                    ui.button('批量补歌词 / 封面', on_click=open_batch_fill_dialog).classes('w-full justify-start').props(
                                        'outline color=primary no-caps')
                                    ui.button('文件名 ↔ 标签', on_click=open_rename_dialog).classes('w-full justify-start').props(
                                        'outline color=primary no-caps')
                                    ui.element('div').classes('scan-rule my-3')
                                    ui.label('竖条图例').classes('sidebar-label mb-1')
                                    for cls, txt in (('lb-both', '歌词 + 封面'), ('lb-lyric', '仅歌词'),
                                                     ('lb-cover', '仅封面'), ('lb-none', '都没有')):
                                        with ui.row().classes('w-full items-center gap-2'):
                                            ui.html('<span class="legend-bar %s"></span>' % cls, sanitize=False)
                                            ui.label(txt).classes('text-xs text-gray-500')
                                    ui.space()

                            with outer.after:
                                with ui.splitter(value=state['split'], limits=(20, 80), on_change=on_split_change).classes(
                                        'w-full h-full min-w-0') as inner:
                                    with inner.before:
                                        with ui.card().classes('list-panel w-full h-full min-w-0 flex flex-col'):
                                            with ui.row().classes('w-full justify-between items-center mb-1 pr-2'):
                                                ui.label('歌曲列表').classes('scan-item-title')
                                                with ui.row().classes('gap-1 items-center'):
                                                    ui_refs['view_toggle'] = ui.toggle(
                                                        {'both': '全部', 'folders': '仅文件夹', 'songs': '仅音乐'},
                                                        value=state.get('view_mode') or 'both',
                                                        on_change=on_view_change).props('dense no-caps size=sm unelevated').classes('view-toggle')
                                                    ui_refs['compact_btn'] = ui.button(
                                                        '紧凑' if state['compact'] else '舒适',
                                                        on_click=toggle_compact).props('flat dense color=primary size=sm no-caps')
                                                    ui.button('全选 / 取消', on_click=toggle_select_all).props(
                                                        'flat dense color=primary size=sm no-caps')
                                            with ui.column().classes('w-full overflow-y-auto flex-1 min-w-0'):
                                                render_list()

                                    with inner.after:
                                        with ui.card().classes('detail-card w-full h-full surface overflow-y-auto min-w-0'):
                                            with ui.row().classes('w-full items-center gap-3 mb-3 pr-2'):
                                                ui.label('歌曲详情').classes('scan-item-title')
                                                ui.space()
                                                ui.label('封面大小').classes('text-xs text-gray-500 whitespace-nowrap')
                                                ui.slider(min=120, max=360, step=8, value=state['cover_size'],
                                                          on_change=on_cover_size_change).classes('w-32')
                                                ui_refs['cover_size_label'] = ui.label("%dpx" % int(state['cover_size'])).classes(
                                                    'text-xs text-gray-400 w-9 whitespace-nowrap')
                                            render_editor()

                    ui.html(PLAYER_BAR_HTML, sanitize=False).classes('w-full shrink-0')
                    _trace('root library built')

            # 2) 音频工具箱（批量处理 / 可视化编辑，含 MP4 转 AMV）
            with pages['toolbox']:
                toolbox_page.build_toolbox_page(ctx)
            _trace('root toolbox built')
            # 3) 在线搜歌
            with pages['search']:
                extra_pages.build_search_page(ctx)
            _trace('root search built')

            for k, page in pages.items():
                page.set_visibility(k == 'library')

    # 页面加载后应用保存的主题 / 主题色 / 字号
    ui.timer(0.05, apply_theme_to_page, once=True)
    _trace('root done')

def start():
    """启动入口：脚本直跑（__main__）与编译后 import app（release .pyd）都会调用。"""
    freeze_support()

    def _excepthook(exc_type, exc, tb):
        try:
            log_error(''.join(traceback.format_exception(exc_type, exc, tb)))
        except Exception:
            pass
        try:
            sys.__excepthook__(exc_type, exc, tb)
        except Exception:
            pass

    def _thread_excepthook(args):
        try:
            log_error(''.join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback)))
        except Exception:
            pass

    sys.excepthook = _excepthook
    try:
        threading.excepthook = _thread_excepthook
    except Exception:
        pass

    def _watch_window(pid):
        while _native_win.pid_alive(pid):
            time.sleep(0.3)
        os._exit(0)  # 窗口被关闭（或窗口子进程异常退出）→ 整个程序退出

    if _NATIVE_WINDOW and _native_win.pid_alive(_NATIVE_WINDOW['pid']):
        # 轻量窗口子进程已在导入 nicegui 之前启动（见文件顶部），这里只负责起服务。
        threading.Thread(target=_watch_window, args=(_NATIVE_WINDOW['pid'],), daemon=True).start()
        _native_win.trace('app.py server starting (ui.run native=False)')
        # reconnect_timeout 默认 3 秒太短：引擎心跳 interval=4s / timeout=2s，页面稍卡一下就会
        # 掉线并弹出「Connection lost」甚至整页重载。放宽到 30 秒，页面短暂无响应或被最小化
        # 时保持连接；language='zh-CN' 让内置断线提示也显示中文。
        ui.run(root, title="MP3 管理器", native=False, show=False, reload=False, language='zh-CN',
               reconnect_timeout=30, host='127.0.0.1', port=_NATIVE_WINDOW['port'])
    else:
        # 兜底：轻量窗口子进程没能启动时，退回 NiceGUI 自带 native 模式
        # （nicegui.native 会连带导入 pywebview，约 0.1~0.2 秒，正常启动用不到，按需导入）
        from nicegui import native

        ui.run(root, title="MP3 管理器", native=True, reload=False, language='zh-CN',
               reconnect_timeout=30, window_size=(1400, 900), port=native.find_open_port())



if __name__ == "__main__":
    start()

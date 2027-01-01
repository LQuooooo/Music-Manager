# -*- coding: utf-8 -*-
"""轻量原生窗口辅助模块（本模块不导入 nicegui，子进程启动只要零点几秒）。

背景：NiceGUI 自带 native 模式会再 spawn 一个进程来建窗口，而那个进程要重新导入
整个 nicegui（约 4 秒），所以窗口要等 8 秒多才出现。

现在的做法：
- 父进程（真正跑 NiceGUI 服务的那个）在导入 nicegui 之前先 spawn 本模块的窗口子进程；
- 子进程只依赖 pywebview，立刻显示与当前主题一致的启动画面；
- 父进程的本地服务就绪后，子进程把窗口导航到真实页面；
- 父进程退出 / 窗口被关闭时，两边互相照应，不留孤儿进程。
"""
import ctypes
import json
import os
import socket
import subprocess
import sys
import threading
import time

ENV_CHILD = 'MP3_WIN_CHILD'
ENV_PORT = 'MP3_WIN_PORT'
ENV_PARENT = 'MP3_WIN_PARENT_PID'
ENV_TITLE = 'MP3_WIN_TITLE'
ENV_W = 'MP3_WIN_W'
ENV_H = 'MP3_WIN_H'
ENV_DEBUG = 'MP3_WIN_DEBUG_PORT'  # 仅调试用：设置后给 WebView2 开远程调试端口
ENV_ADOPT = 'MP3_WIN_ADOPT'       # 启动器已提前起好窗口时传端口，app.py 直接沿用、不再重建
ENV_CHILD_PID = 'MP3_WIN_CHILD_PID'

DEFAULT_TITLE = 'MP3 管理器'
DEFAULT_W, DEFAULT_H = 1400, 900
MIN_SIZE = (1000, 640)


def trace(msg):
    """调试用时间线：只有设置了环境变量 MP3_WIN_TRACE（指向文件）才记录。"""
    path = os.environ.get('MP3_WIN_TRACE')
    if path:
        try:
            with open(path, 'a', encoding='utf-8') as f:
                f.write(f'{time.time():.3f} [{os.getpid()}] {msg}\n')
        except Exception:
            pass


def base_dir():
    return os.path.dirname(sys.executable) if getattr(sys, 'frozen', False) else os.path.dirname(os.path.abspath(__file__))


def config_dir():
    base = base_dir()
    try:
        pointer = os.path.join(base, 'config_location.txt')
        if os.path.isfile(pointer):
            d = open(pointer, encoding='utf-8').read().strip()
            if d and os.path.isdir(d):
                return d
    except Exception:
        pass
    return base


def read_theme():
    """读取用户保存的主题与主题色；'auto' 时按系统深浅色判断。"""
    theme, accent = 'light', '#e63946'
    try:
        with open(os.path.join(config_dir(), 'layout.json'), encoding='utf-8') as f:
            data = json.load(f)
        theme = data.get('theme') or theme
        accent = data.get('accent') or accent
    except Exception:
        pass
    if theme == 'auto':
        theme = 'light'
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r'Software\Microsoft\Windows\CurrentVersion\Themes\Personalize') as k:
                light, _ = winreg.QueryValueEx(k, 'AppsUseLightTheme')
                theme = 'light' if light else 'dark'
        except Exception:
            pass
    if theme not in ('light', 'dark'):
        theme = 'light'
    return theme, accent


def pick_port(start=8000, end=8999):
    for port in range(start, end + 1):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.bind(('localhost', port))
                return port
        except OSError:
            continue
    raise OSError('没有可用端口')


# ================= 父进程：spawn 窗口子进程 =================

def spawn_window(title=DEFAULT_TITLE, width=DEFAULT_W, height=DEFAULT_H, port=None):
    """在导入 nicegui 之前调用：起一个只跑 pywebview 的轻量窗口子进程。

    返回 {'proc': Popen, 'port': int}。
    """
    trace('spawn_window enter')
    port = port or pick_port()
    env = os.environ.copy()
    env[ENV_CHILD] = '1'
    env[ENV_PORT] = str(port)
    env[ENV_PARENT] = str(os.getpid())
    env[ENV_TITLE] = title
    env[ENV_W] = str(width)
    env[ENV_H] = str(height)
    if getattr(sys, 'frozen', False):
        cmd = [sys.executable]
    else:
        # 开发/脚本模式：以 app.py 作为入口启动子进程（app.py 顶部识别到 ENV_CHILD 会走 run_child）
        cmd = [sys.executable, os.path.join(base_dir(), 'app.py')]
    creationflags = getattr(subprocess, 'CREATE_NO_WINDOW', 0) if sys.platform == 'win32' else 0
    proc = subprocess.Popen(cmd, env=env, cwd=base_dir(), creationflags=creationflags)
    trace(f'spawn_window child pid={proc.pid} port={port}')
    return {'proc': proc, 'port': port}


# ================= 子进程：启动画面 → 真实页面 =================

def _splash_colors(theme, accent):
    """启动画面的底色与强调色：跟随 layout.json 里选的调色盘，算不出来就退回默认明暗底色。"""
    default_bg = '#191918' if theme == 'dark' else '#f7f6f3'
    try:
        with open(os.path.join(config_dir(), 'layout.json'), encoding='utf-8') as f:
            data = json.load(f)
        import palette as _palette
        pid = data.get('palette') or ''
        if pid:
            bg, acc = _palette.splash_paper(pid, data.get('custom_color') or _palette.DEFAULT_ACCENT,
                                            data.get('custom_mode') or 'light', theme)
            return bg, (acc or accent)
    except Exception:
        pass
    return default_bg, accent


def _logo_path():
    """软件图标文件（黑圆底 + 白色圆环 + 白色双音符），优先 logo.ico，退回旧的 icon.ico。"""
    for name in ('logo.ico', 'icon.ico'):
        p = os.path.join(base_dir(), name)
        if os.path.isfile(p):
            return p
    return ''


_LOGO_URI = None


def _logo_data_uri():
    """logo.png 的 data URI（启动画面用）；读不到返回空串。"""
    global _LOGO_URI
    if _LOGO_URI is None:
        _LOGO_URI = ''
        for name in ('logo.png',):
            p = os.path.join(base_dir(), name)
            try:
                if os.path.isfile(p):
                    import base64
                    with open(p, 'rb') as f:
                        _LOGO_URI = 'data:image/png;base64,' + base64.b64encode(f.read()).decode('ascii')
                    break
            except Exception:
                pass
    return _LOGO_URI


def apply_window_icon(hwnd):
    """把窗口的标题栏/任务栏图标换成软件图标（exe 内嵌图标在开发期换不了，运行时改窗口图标即可）。"""
    path = _logo_path()
    if not path:
        return
    try:
        u32 = ctypes.windll.user32
        u32.LoadImageW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint,
                                   ctypes.c_int, ctypes.c_int, ctypes.c_uint]
        u32.LoadImageW.restype = ctypes.c_void_p
        u32.SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t]
        IMAGE_ICON, LR_LOADFROMFILE = 1, 0x10
        cx_s, cy_s = u32.GetSystemMetrics(49), u32.GetSystemMetrics(50)   # SM_CXSMICON / SM_CYSMICON
        cx_b, cy_b = u32.GetSystemMetrics(11), u32.GetSystemMetrics(12)   # SM_CXICON / SM_CYICON
        h_small = u32.LoadImageW(None, path, IMAGE_ICON, cx_s or 16, cy_s or 16, LR_LOADFROMFILE)
        h_big = u32.LoadImageW(None, path, IMAGE_ICON, cx_b or 32, cy_b or 32, LR_LOADFROMFILE)
        if h_small:
            u32.SendMessageW(hwnd, 0x0080, 0, h_small)  # WM_SETICON, ICON_SMALL
        if h_big:
            u32.SendMessageW(hwnd, 0x0080, 1, h_big)    # WM_SETICON, ICON_BIG
        trace(f'window_icon set small={bool(h_small)} big={bool(h_big)}')
    except Exception:
        pass


def _splash_html(theme, accent, bg=None):
    if theme == 'dark':
        bg = bg or '#191918'
        fg, sub, track = '#e8e5e0', 'rgba(232, 229, 224, 0.5)', 'rgba(232, 229, 224, 0.14)'
    else:
        bg = bg or '#f7f6f3'
        fg, sub, track = '#37352f', 'rgba(55, 53, 47, 0.5)', 'rgba(55, 53, 47, 0.12)'
    logo = _logo_data_uri()
    logo_tag = ('<img class="logo" src="' + logo + '" alt="">' if logo else '')
    html = (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><style>'
        "html,body{margin:0;height:100%;background:" + bg + ";color:" + fg + ";"
        "font-family:'Microsoft YaHei UI','Microsoft YaHei','Segoe UI',system-ui,sans-serif;"
        'display:flex;align-items:center;justify-content:center;overflow:hidden;'
        '-webkit-user-select:none;user-select:none}'
        '.box{display:flex;flex-direction:column;align-items:center;gap:12px}'
        '.logo{width:68px;height:68px;display:block;border-radius:50%}'
        '.spin{width:26px;height:26px;border-radius:50%;border:3px solid ' + track + ';border-top-color:' + accent + ';'
        'animation:spin .8s linear infinite}'
        '.spin.sm{width:13px;height:13px;border-width:2px;flex:none}'
        '.name{font-size:20px;font-weight:600;letter-spacing:.06em}'
        '.tip{font-size:12px;color:' + sub + ';letter-spacing:.1em;display:flex;align-items:center;gap:7px}'
        '@keyframes spin{to{transform:rotate(360deg)}}'
        '</style></head><body><div class="box">' + logo_tag +
        '<div class="name">MP3 管理器</div>'
        '<div class="tip"><span class="spin sm"></span>正在启动…</div></div></body></html>'
    )
    return bg, html


def pid_alive(pid):
    """进程是否还在（用来监视窗口子进程）。打不开句柄按已退出处理。"""
    if not pid:
        return False
    SYNCHRONIZE = 0x00100000
    try:
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(SYNCHRONIZE, False, int(pid))
        if not h:
            return False
        try:
            return k32.WaitForSingleObject(h, 0) != 0  # 0 = 已 signaled，即已退出
        finally:
            k32.CloseHandle(h)
    except Exception:
        return False


def _parent_alive(parent_pid):
    if not parent_pid:
        return True
    SYNCHRONIZE = 0x00100000
    try:
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(SYNCHRONIZE, False, int(parent_pid))
        if not h:
            return True  # 打不开就不做判断，避免误杀
        try:
            return k32.WaitForSingleObject(h, 0) != 0  # 已 signaled(0) 表示父进程已退出
        finally:
            k32.CloseHandle(h)
    except Exception:
        return True


def _watch_parent(parent_pid):
    while True:
        if not _parent_alive(parent_pid):
            os._exit(0)
        time.sleep(0.4)


def _wait_port(port, parent_pid, timeout=120):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not _parent_alive(parent_pid):
            return None
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.settimeout(0.2)
                if s.connect_ex(('127.0.0.1', port)) == 0:
                    return f'http://127.0.0.1:{port}/'
        except Exception:
            pass
        time.sleep(0.04)
    return None


# ---- 窗口外框（标题栏/边框）配色：跟随应用主题，避免深色界面顶着一条白标题栏 ----

def _colorref(hex_rgb):
    """'#rrggbb' -> COLORREF (0x00BBGGRR)。"""
    s = hex_rgb.lstrip('#')
    r, g, b = int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)
    return (b << 16) | (g << 8) | r


_FRAME_COLORS = {
    # 标题栏底色 / 标题文字 / 边框颜色，与页面 --paper / --ink 对齐
    'dark': (_colorref('#191918'), _colorref('#e8e5e0'), _colorref('#2a2a28')),
    'light': (_colorref('#f7f6f3'), _colorref('#37352f'), _colorref('#dedbd5')),
}

_DWMWA_USE_IMMERSIVE_DARK_MODE = 20
_DWMWA_USE_IMMERSIVE_DARK_MODE_OLD = 19  # 早期 Win10 1903/1909 用的属性号
_DWMWA_BORDER_COLOR = 34
_DWMWA_CAPTION_COLOR = 35
_DWMWA_TEXT_COLOR = 36


def apply_frame_theme(hwnd, theme):
    """让系统绘制的标题栏/边框跟随应用主题（Win10 走深色标题栏，Win11 再自动上色）。"""
    dark = 1 if theme == 'dark' else 0
    cap, text, border = _FRAME_COLORS['dark' if dark else 'light']
    try:
        dwm = ctypes.windll.dwmapi
        dwm.DwmSetWindowAttribute.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint]
        dwm.DwmSetWindowAttribute.restype = ctypes.c_long
        for attr, val in ((_DWMWA_USE_IMMERSIVE_DARK_MODE, dark),
                          (_DWMWA_USE_IMMERSIVE_DARK_MODE_OLD, dark),
                          (_DWMWA_CAPTION_COLOR, cap),
                          (_DWMWA_TEXT_COLOR, text),
                          (_DWMWA_BORDER_COLOR, border)):
            v = ctypes.c_int(val)
            dwm.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(v), ctypes.sizeof(v))
    except Exception:
        return
    # 强制重画非客户区，让新配色立刻生效
    try:
        u32 = ctypes.windll.user32
        u32.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                                     ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint]
        SWP_NOSIZE, SWP_NOMOVE, SWP_NOZORDER, SWP_NOACTIVATE, SWP_FRAMECHANGED = 0x0001, 0x0002, 0x0004, 0x0010, 0x0020
        u32.SetWindowPos(hwnd, None, 0, 0, 0, 0,
                         SWP_NOSIZE | SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED)
        # Win10 上设完属性后标题栏不会自己重画：先让非客户区走一次"未激活→激活"，
        # 逼系统按新属性重新绘制标题栏（网上验证过的做法，比改窗口大小抖动稳妥）
        u32.SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t]
        u32.SendMessageW(hwnd, 0x0086, 0, 0)  # WM_NCACTIVATE(FALSE)
        u32.SendMessageW(hwnd, 0x0086, 1, 0)  # WM_NCACTIVATE(TRUE)
    except Exception:
        pass


def _find_own_window(pid, timeout=20.0):
    """轮询查找当前进程创建的顶层窗口句柄（pywebview 的主窗口）。返回 (hwnd, 是否已显示)。"""
    u32 = ctypes.windll.user32
    u32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
    u32.GetWindowLongW.argtypes = [ctypes.c_void_p, ctypes.c_int]
    u32.GetWindowLongW.restype = ctypes.c_long
    u32.GetWindowTextLengthW.argtypes = [ctypes.c_void_p]
    u32.GetWindowTextLengthW.restype = ctypes.c_int
    u32.IsWindowVisible.argtypes = [ctypes.c_void_p]
    u32.IsWindowVisible.restype = ctypes.c_int
    proto = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    WS_CAPTION = 0x00C00000
    deadline = time.time() + timeout
    while time.time() < deadline:
        found = []

        def _cb(hwnd, _lparam):
            wpid = ctypes.c_ulong(0)
            u32.GetWindowThreadProcessId(hwnd, ctypes.byref(wpid))
            if wpid.value != pid:
                return True
            if (u32.GetWindowLongW(hwnd, -16) & WS_CAPTION) != WS_CAPTION:
                return True
            if u32.GetWindowTextLengthW(hwnd) <= 0:
                return True
            found.append(hwnd)
            return False

        try:
            u32.EnumWindows(proto(_cb), 0)
        except Exception:
            return 0, False
        if found:
            vis = bool(u32.IsWindowVisible(found[0]))
            trace(f'find_own_window hwnd={found[0]} visible={vis}')
            return found[0], vis
        time.sleep(0.02)
    return 0, False


def _frame_theme_keeper():
    """窗口创建后立刻把标题栏/边框换成应用主题色，之后跟随设置变化。"""
    try:
        hwnd, visible = _find_own_window(os.getpid())
        if not hwnd:
            return
        theme, _ = read_theme()
        trace(f'frame_theme hwnd={hwnd} visible={visible} -> {theme}')
        apply_frame_theme(hwnd, theme)
        apply_window_icon(hwnd)  # 标题栏/任务栏换成黑色谱号图标
        # 有些系统只在窗口显示后才接受 DWM 配色，显示时再补一次
        deadline = time.time() + 5
        while not visible and time.time() < deadline:
            if ctypes.windll.user32.IsWindowVisible(hwnd):
                apply_frame_theme(hwnd, theme)
                apply_window_icon(hwnd)  # WebView2 初始化完可能刷掉图标，显示后再设一次
                break
            time.sleep(0.05)
        last = theme
        while True:
            time.sleep(0.8)
            try:
                theme, _ = read_theme()
            except Exception:
                continue
            if theme != last:
                trace(f'frame_theme changed -> {theme}')
                apply_frame_theme(hwnd, theme)
                last = theme
    except Exception:
        pass


def _set_app_user_model_id():
    """给窗口子进程单独的 AppUserModelID：否则 Win10 任务栏按 exe 路径分组、按钮图标取自
    exe 内嵌资源，运行时设的窗口图标只在标题栏生效，任务栏不会跟着变。"""
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('MP3Manager.Window')
    except Exception:
        pass


def run_child():
    """窗口子进程入口：马上显示启动画面，服务就绪后切到真实页面。"""
    trace(f'run_child enter, nicegui_imported={"nicegui" in sys.modules}')
    _set_app_user_model_id()
    port = int(os.environ.get(ENV_PORT) or 0)
    parent_pid = int(os.environ.get(ENV_PARENT) or 0)
    title = os.environ.get(ENV_TITLE) or DEFAULT_TITLE
    width = int(os.environ.get(ENV_W) or DEFAULT_W)
    height = int(os.environ.get(ENV_H) or DEFAULT_H)
    if not port:
        return 1
    theme, accent = read_theme()
    bg, accent = _splash_colors(theme, accent)
    _, splash = _splash_html(theme, accent, bg)

    import webview  # 这一句之后才是 GUI 组件，pywebview 导入很快
    trace('webview imported')
    dbg = os.environ.get(ENV_DEBUG)
    if dbg:
        try:
            webview.settings['REMOTE_DEBUGGING_PORT'] = int(dbg)
        except Exception:
            pass

    window = webview.create_window(title, html=splash, width=width, height=height,
                                   min_size=MIN_SIZE, background_color=bg)
    trace('window created')
    if parent_pid:
        threading.Thread(target=_watch_parent, args=(parent_pid,), daemon=True).start()
    threading.Thread(target=_frame_theme_keeper, daemon=True).start()

    def boot():
        url = _wait_port(port, parent_pid)
        trace(f'port ready url={url}')
        if url:
            try:
                window.load_url(url)
            except Exception as ex:
                print(f'加载页面失败：{ex}')

    # 通过 pywebview 的 icon 参数把 WinForms 窗口图标设成软件图标：只靠 WM_SETICON 时
    # 标题栏会变，但任务栏按钮仍沿用 exe 内嵌的旧图标（WinForms Form.Icon 没变）。
    icon = _logo_path()
    webview.start(boot, icon=icon or None)
    return 0

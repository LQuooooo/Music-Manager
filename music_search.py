"""在线音乐检索与下载（离线工具里的联网模块）。

数据来源：
  - 网易云音乐公开接口：歌曲 / 歌手检索、歌手热门歌曲（只提供信息，用于查找并跳转官方页面）
  - ccMixter：CC 授权音乐，可直接下载（需要下载时带上来源页 Referer）
  - 任意 http/https 音频直链：用户确认有权保存时下载

说明：本模块只做公开检索与合法来源下载；网易云账号登录与下载已独立到 netease_dl.py，仅使用用户本人账号的合法权限，不绕过 VIP 限制。
"""
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36')
NETEASE_HEADERS = {'User-Agent': UA, 'Referer': 'https://music.163.com/'}
CC_PREFERRED = {
    'mp3': ['mp3', 'ogg', 'flac', 'm4a', 'wav', 'opus'],
    'flac': ['flac', 'wav', 'mp3', 'ogg', 'm4a', 'opus'],
    'ogg': ['ogg', 'mp3', 'flac', 'm4a', 'wav', 'opus'],
}
MIME_EXT = {
    'audio/mpeg': 'mp3', 'audio/mp3': 'mp3', 'audio/flac': 'flac', 'audio/x-flac': 'flac',
    'audio/mp4': 'm4a', 'audio/x-m4a': 'm4a', 'audio/aac': 'aac', 'audio/aacp': 'aac',
    'audio/ogg': 'ogg', 'application/ogg': 'ogg', 'audio/opus': 'opus',
    'audio/wav': 'wav', 'audio/x-wav': 'wav', 'audio/wave': 'wav',
}
AUDIO_DOWNLOAD_EXTS = {'.mp3', '.flac', '.ogg', '.opus', '.m4a', '.aac', '.wav', '.mp4', '.webm'}


class SearchError(Exception):
    pass


class DownloadError(Exception):
    pass


def _http(url, timeout=10, headers=None, referer=None, retries=0):
    h = {'User-Agent': UA, 'Accept': '*/*', 'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8'}
    if referer:
        h['Referer'] = referer
    if headers:
        h.update(headers)
    last_err = None
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, headers=h)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read(), resp.headers, resp.geturl()
        except urllib.error.HTTPError as e:
            last_err = SearchError(f'服务器返回 HTTP {e.code}')
            if e.code in (500, 502, 503, 504) and attempt < retries:
                time.sleep(0.8)
                continue
            raise last_err from e
        except urllib.error.URLError as e:
            last_err = SearchError(f'网络连接失败：{getattr(e, "reason", e)}')
            if attempt < retries:
                time.sleep(0.8)
                continue
            raise last_err from e
        except TimeoutError as e:
            last_err = SearchError('网络请求超时')
            if attempt < retries:
                time.sleep(0.8)
                continue
            raise last_err from e
    raise last_err or SearchError('网络请求失败')


def _get_json(url, timeout=10, headers=None, referer=None):
    raw, _, _ = _http(url, timeout=timeout, headers=headers, referer=referer)
    try:
        return json.loads(raw.decode('utf-8', 'replace'))
    except Exception as e:
        raise SearchError('返回数据无法解析') from e


# ================= 网易云音乐（仅检索信息） =================
def search_netease_songs(query, limit=20):
    query = (query or '').strip()
    if not query:
        return []
    limit = max(1, min(30, int(limit)))
    url = 'https://music.163.com/api/search/get?s=' + urllib.parse.quote(query) + f'&type=1&limit={limit}&offset=0'
    try:
        data = _get_json(url, timeout=8, headers=NETEASE_HEADERS)
    except SearchError as e:
        raise SearchError(f'网易云搜索失败：{e}')
    songs = (data.get('result') or {}).get('songs') or []
    out = []
    for s in songs:
        out.append({
            'id': s.get('id'),
            'title': s.get('name') or '',
            'artist': ' / '.join(a.get('name', '') for a in (s.get('artists') or []) if a.get('name')),
            'album': (s.get('album') or {}).get('name') or '',
            'duration': s.get('duration') or 0,
            'page_url': f'https://music.163.com/#/song?id={s.get("id")}',
        })
    return out


def search_netease_artists(query, limit=10):
    query = (query or '').strip()
    if not query:
        return []
    limit = max(1, min(20, int(limit)))
    url = 'https://music.163.com/api/search/get?s=' + urllib.parse.quote(query) + f'&type=100&limit={limit}&offset=0'
    try:
        data = _get_json(url, timeout=8, headers=NETEASE_HEADERS)
    except SearchError as e:
        raise SearchError(f'网易云搜索失败：{e}')
    artists = (data.get('result') or {}).get('artists') or []
    out = []
    for a in artists:
        alias = a.get('alias') or []
        if isinstance(alias, str):
            alias = [alias]
        out.append({
            'id': a.get('id'),
            'name': a.get('name') or '',
            'alias': ' / '.join(x for x in alias if x),
            'music_size': a.get('musicSize') or a.get('songSize') or 0,
            'album_size': a.get('albumSize') or 0,
            'page_url': f'https://music.163.com/#/artist?id={a.get("id")}',
        })
    return out


def get_netease_artist_songs(artist_id, limit=30):
    artist_id = int(artist_id)
    limit = max(1, min(50, int(limit)))
    url = f'https://music.163.com/api/artist/{artist_id}'
    try:
        data = _get_json(url, timeout=8, headers=NETEASE_HEADERS)
    except SearchError as e:
        raise SearchError(f'读取歌手歌曲失败：{e}')
    songs = data.get('hotSongs') or []
    out = []
    for s in songs[:limit]:
        out.append({
            'id': s.get('id'),
            'title': s.get('name') or '',
            'artist': ' / '.join(a.get('name', '') for a in (s.get('artists') or []) if a.get('name')),
            'album': (s.get('album') or {}).get('name') or '',
            'duration': s.get('duration') or 0,
            'page_url': f'https://music.163.com/#/song?id={s.get("id")}',
        })
    return out


# ================= ccMixter（CC 授权，可下载） =================
def _parse_ps(ps):
    """把 '4:39' / '1:02:03' 转成秒。"""
    try:
        parts = [int(p) for p in str(ps).split(':')]
    except Exception:
        return 0
    sec = 0
    for p in parts:
        sec = sec * 60 + p
    return sec


def search_ccmixter(query, limit=10):
    query = (query or '').strip()
    if not query:
        return []
    limit = max(1, min(10, int(limit)))
    url = 'http://ccmixter.org/api/query?f=json&limit=' + str(limit) + '&search=' + urllib.parse.quote(query)
    try:
        try:
            raw, _, _ = _http(url, timeout=15, retries=2)
        except SearchError:
            raw, _, _ = _http(url.replace('http://', 'https://', 1), timeout=15, retries=2)
        data = json.loads(raw.decode('utf-8', 'replace'))
    except SearchError as e:
        raise SearchError(f'ccMixter 搜索失败：{e}')
    except Exception as e:
        raise SearchError('ccMixter 返回数据无法解析') from e
    if not isinstance(data, list):
        return []
    out = []
    for x in data:
        formats, sizes = {}, {}
        dur = 0
        for f in x.get('files') or []:
            name = (f.get('file_name') or '')
            ext = os.path.splitext(name)[1].lower().lstrip('.')
            if ext not in ('mp3', 'flac', 'ogg', 'opus', 'm4a', 'wav'):
                continue
            du = (f.get('download_url') or '').strip()
            if not du:
                continue
            formats.setdefault(ext, du)
            info = f.get('file_format_info') or {}
            if not dur:
                dur = _parse_ps(info.get('ps'))
            try:
                sizes[ext] = int(f.get('file_rawsize') or 0)
            except (TypeError, ValueError):
                sizes[ext] = 0
        if not formats:
            continue
        out.append({
            'id': x.get('upload_id'),
            'title': (x.get('upload_name') or '').strip() or '未命名',
            'artist': (x.get('user_name') or x.get('user_real_name') or '佚名').strip(),
            'license': x.get('license_name') or 'Creative Commons',
            'license_url': x.get('license_url') or '',
            'page_url': x.get('file_page_url') or 'https://ccmixter.org/',
            'duration': dur,
            'formats': formats,
            'sizes': sizes,
            'tags': (x.get('upload_tags') or '').strip(),
        })
    return out


def pick_cc_file(item, prefer='mp3'):
    order = CC_PREFERRED.get(prefer, CC_PREFERRED['mp3'])
    formats = item.get('formats') or {}
    for ext in order:
        if ext in formats:
            return ext, formats[ext]
    if formats:
        ext = next(iter(formats))
        return ext, formats[ext]
    return None, None


# ================= 下载 =================
def sanitize_filename(name, max_len=120):
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', str(name or '')).strip().rstrip('. ')
    name = name[:max_len].rstrip('. ')
    return name or 'audio'


def unique_dest(dest_dir, filename):
    stem, ext = os.path.splitext(sanitize_filename(filename))
    candidate = os.path.join(dest_dir, stem + ext)
    i = 2
    while os.path.exists(candidate):
        candidate = os.path.join(dest_dir, f'{stem} ({i}){ext}')
        i += 1
    return candidate


def _ext_from_url(url):
    path = urllib.parse.urlparse(url).path
    return os.path.splitext(urllib.parse.unquote(path))[1].lower().lstrip('.')


def download_file(url, dest_dir, filename=None, referer=None, timeout=120, progress=None):
    """流式下载到 dest_dir；返回最终文件路径。progress(done_bytes, total_bytes) 可为 None。"""
    url = (url or '').strip()
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ('http', 'https') or not parsed.netloc:
        raise DownloadError('下载地址必须是 http/https 链接')
    os.makedirs(dest_dir, exist_ok=True)
    auto_name = not filename
    if not filename:
        filename = os.path.basename(urllib.parse.unquote(parsed.path)) or 'audio'
    headers = {'User-Agent': UA, 'Accept': '*/*'}
    if referer:
        headers['Referer'] = referer
    req = urllib.request.Request(url, headers=headers)
    tmp = None
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            ctype = (resp.headers.get('Content-Type') or '').split(';')[0].strip().lower()
            if ctype.startswith('text/html'):
                raise DownloadError('该链接返回的是网页而不是音频文件')
            base, ext = os.path.splitext(sanitize_filename(filename))
            if not ext or (auto_name and ext.lower() not in AUDIO_DOWNLOAD_EXTS):
                mime_ext = MIME_EXT.get(ctype, '')
                if mime_ext:
                    base = os.path.splitext(base)[0] if ext else base
                    ext = '.' + mime_ext
                elif not ext:
                    ext = '.bin'
            target = unique_dest(dest_dir, base + ext)
            tmp = target + f'.part-{os.getpid()}'
            length = (resp.headers.get('Content-Length') or '').strip()
            expected_size = int(length) if re.fullmatch(r'[0-9]+', length) else None
            total = expected_size or 0
            done, last_cb = 0, 0
            with open(tmp, 'wb') as f:
                while True:
                    chunk = resp.read(262144)
                    if not chunk:
                        break
                    f.write(chunk)
                    done += len(chunk)
                    if progress and (done - last_cb >= 524288 or (total and done >= total)):
                        last_cb = done
                        try:
                            progress(done, total)
                        except Exception:
                            pass
        actual_size = os.path.getsize(tmp)
        if not actual_size:
            raise DownloadError('下载结果为空文件')
        if expected_size is not None and actual_size != expected_size:
            raise DownloadError(f'下载大小不符：期望 {expected_size} 字节，实际 {actual_size} 字节')
        os.replace(tmp, target)
        return target
    except DownloadError:
        if tmp and os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass
        raise
    except urllib.error.HTTPError as e:
        if tmp and os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass
        raise DownloadError(f'下载失败：服务器返回 HTTP {e.code}') from e
    except urllib.error.URLError as e:
        if tmp and os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass
        raise DownloadError(f'下载失败：{getattr(e, "reason", e)}') from e
    except Exception as e:
        if tmp and os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass
        raise DownloadError(f'下载失败：{e}') from e


def download_ccmixter_track(item, dest_dir, prefer='mp3', progress=None):
    ext, url = pick_cc_file(item, prefer)
    if not url:
        raise DownloadError('该曲目没有可用的音频文件')
    filename = f"{item.get('artist') or '未知歌手'} - {item.get('title') or '未命名'}.{ext}"
    path = download_file(url, dest_dir, filename=filename, referer=item.get('page_url') or 'https://ccmixter.org/',
                         progress=progress)
    return path, ext

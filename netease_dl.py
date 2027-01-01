"""网易云音乐账号登录与下载内核（纯 Python，零 Node 依赖）。

定位：把自己当作网易云网页版，调用网页版自身的 /weapi/* 接口，
只使用用户本人账号（含黑胶 VIP）依法获得的播放/下载权限：
  - 必须扫码登录或导入本人 Cookie；未登录不尝试绕过权限
  - 拿到 audio url 且 freeTrialInfo 为空才允许下载，试听片段一律拒绝
  - 音质不足时按高到低自动降级，并如实标注实际格式与码率

协议（与网页版一致）：
  params    = Base64(AES-128-CBC(AES-128-CBC(JSON, presetKey, iv), secretKey, iv))
  encSecKey = Hex(RSA_NO_PADDING(reverse(secretKey) 左补零到 128 字节))

本模块不依赖 NiceGUI，便于单独单元测试；UI 层在 extra_pages.py。
"""
import base64
import json
import os
import random
import re
import secrets
import string
import threading
import time
import urllib.parse
from datetime import datetime, timezone, timedelta

import requests
from Crypto.Cipher import AES
from Crypto.PublicKey import RSA

import audio_tags

BASE_URL = 'https://music.163.com'
UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36')
OS_PROFILE = {
    'os': 'pc',
    'appver': '3.1.17.204416',
    'osver': 'Microsoft-Windows-10-Professional-build-19045-64bit',
    'channel': 'netease',
}
AUTH_COOKIE_KEYS = ('MUSIC_U', '__csrf', '__remember_me', 'MUSIC_A', 'NMTID')

IV = b'0102030405060708'
PRESET_KEY = b'0CoJUm6Qyw8W8jud'
BASE62 = string.ascii_lowercase + string.ascii_uppercase + string.digits
PUBLIC_KEY = (
    '-----BEGIN PUBLIC KEY-----\n'
    'MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQDgtQn2JZ34ZC28NWYpAUd98iZ37BUrX/aKzmFbt7clFSs6sXqHauqKWqdtLkF2KexO40H1YTX8z2lSgBBOAxLsvaklV8k4cBFK9snQXE9/DDaFt6Rr7iVZMldczhC0JNgTz+SHXT6CBHuX3e9SdB1Ua44oncaTWz7OBGLbCiK45wIDAQAB\n'
    '-----END PUBLIC KEY-----'
)
RSA_BLOCK_SIZE = 128
_RSA_KEY = RSA.import_key(PUBLIC_KEY)

QUALITY_LIST = [
    {'value': 'standard', 'label': '标准 128k', 'short': '标准', 'encode': 'mp3', 'desc': 'MP3 128kbps'},
    {'value': 'higher', 'label': '较高 192k', 'short': '较高', 'encode': 'mp3', 'desc': 'MP3 192kbps'},
    {'value': 'exhigh', 'label': '极高 320k', 'short': '极高', 'encode': 'mp3', 'desc': 'MP3 320kbps'},
    {'value': 'lossless', 'label': '无损 FLAC', 'short': '无损', 'encode': 'flac', 'desc': 'FLAC 无损，需黑胶 VIP'},
    {'value': 'hires', 'label': 'Hi-Res', 'short': 'Hi-Res', 'encode': 'flac', 'desc': 'Hi-Res 高解析，需 VIP 等级'},
    {'value': 'jymaster', 'label': '超清母带', 'short': '母带', 'encode': 'flac', 'desc': '超清母带，需更高会员等级'},
]
QUALITY_MAP = {q['value']: q for q in QUALITY_LIST}
QUALITY_CHAIN = ['jymaster', 'hires', 'lossless', 'exhigh', 'higher', 'standard']


def quality_label(level):
    return (QUALITY_MAP.get(level) or {}).get('label', level or '')


def _http_date_expires(value):
    try:
        from email.utils import parsedate_to_datetime
        dt = parsedate_to_datetime(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp() < time.time()
    except Exception:
        return False


class NeteaseError(Exception):
    def __init__(self, message, code=-1, raw=None):
        super().__init__(message)
        self.code = code
        self.raw = raw


# ================================ weapi 加密 ================================

def aes_cbc_encrypt(text, key):
    """AES-128-CBC 加密并做 PKCS7 填充，返回 Base64 字符串（与 Node crypto 一致）。"""
    key = key.encode('utf-8') if isinstance(key, str) else key
    data = text.encode('utf-8') if isinstance(text, str) else text
    pad_len = 16 - (len(data) % 16)
    data += bytes([pad_len]) * pad_len
    return base64.b64encode(AES.new(key, AES.MODE_CBC, IV).encrypt(data)).decode('ascii')


def random_secret():
    return ''.join(secrets.choice(BASE62) for _ in range(16))


def rsa_encrypt_secret(secret):
    raw = secret[::-1].encode('utf-8')
    if len(raw) > RSA_BLOCK_SIZE:
        raise NeteaseError('secretKey 过长')
    padded = b'\x00' * (RSA_BLOCK_SIZE - len(raw)) + raw
    # textbook RSA（等价于 Node 的 RSA_NO_PADDING）：c = m^e mod n
    c = pow(int.from_bytes(padded, 'big'), _RSA_KEY.e, _RSA_KEY.n)
    return c.to_bytes(RSA_BLOCK_SIZE, 'big').hex()


def weapi_with_secret(obj, secret):
    text = json.dumps(obj, separators=(',', ':'), ensure_ascii=False)
    first = aes_cbc_encrypt(text, PRESET_KEY)
    return {
        'params': aes_cbc_encrypt(first, secret),
        'encSecKey': rsa_encrypt_secret(secret),
    }


def weapi(obj):
    return weapi_with_secret(obj, random_secret())


# ================================ 工具函数 ================================

def parse_cookie_string(text):
    out = {}
    for part in str(text or '').split(';'):
        if '=' not in part:
            continue
        k, v = part.split('=', 1)
        k = k.strip()
        if k:
            out[k] = v.strip()
    return out


def encode_cookie(obj):
    return '; '.join(f'{k}={v}' for k, v in obj.items()
                     if v is not None and v != '')


def default_device():
    nuid = secrets.token_hex(32)
    ts = int(time.time() * 1000)
    letters = ''.join(secrets.choice(string.ascii_lowercase) for _ in range(6))
    return {
        'nuid': nuid,
        'nnid': f'{nuid},{ts}',
        'wnmcid': f'{letters}.{ts}.01.0',
        'deviceId': ''.join(secrets.choice('0123456789ABCDEF') for _ in range(52)),
        'nmtid': '00O' + secrets.token_hex(19),
    }


def to_https(url):
    if not url:
        return ''
    if url.startswith('http://') and ('126.net' in url or '163.com' in url):
        return 'https://' + url[7:]
    return url


def normalize_song(raw):
    if not isinstance(raw, dict):
        return {}
    sid = raw.get('id')
    if sid is None:
        return {}
    artists = raw.get('artists') or raw.get('ar') or []
    if isinstance(artists, list):
        artist = ' / '.join(str(a.get('name', '')) for a in artists if isinstance(a, dict) and a.get('name'))
    else:
        artist = str(artists or '')
    artist = artist or str(raw.get('artist', {}).get('name', '') if isinstance(raw.get('artist'), dict) else raw.get('artist', '')) or '未知歌手'
    album = raw.get('album') or raw.get('al') or {}
    if isinstance(album, dict):
        album_name = str(album.get('name', '') or '')
        cover = to_https(album.get('picUrl') or album.get('pic_str') or '')
    else:
        album_name = str(album or '')
        cover = ''
    pic = raw.get('picUrl') or raw.get('cover') or ''
    if not cover and isinstance(pic, str) and pic.startswith('http'):
        cover = to_https(pic)
    return {
        'id': str(sid),
        'name': str(raw.get('name') or f'歌曲 {sid}'),
        'artist': artist,
        'album': album_name,
        'cover': cover,
        'duration': int(raw.get('duration') or raw.get('dt') or 0),
        'fee': int(raw.get('fee') or 0),
        'page_url': f'{BASE_URL}/#/song?id={sid}',
    }


def sanitize_filename(name, max_len=80):
    RESERVED = {'CON', 'PRN', 'AUX', 'NUL', *(f'COM{i}' for i in range(1, 10)), *(f'LPT{i}' for i in range(1, 10))}
    s = re.sub(r'[\x00-\x1f\x7f]', '', str(name or ''))
    s = re.sub(r'[\\/:*?"<>|]', '_', s)
    s = re.sub(r'\s+', ' ', s).strip(' .')
    if not s:
        s = '未命名'
    if s.split('.')[0].upper() in RESERVED:
        s = '_' + s
    return s[:max_len].rstrip(' .') or '未命名'


def format_filename(template, song):
    vals = {
        'name': sanitize_filename(song.get('name', ''), 60),
        'artist': sanitize_filename(song.get('artist', ''), 40),
        'album': sanitize_filename(song.get('album', ''), 40),
        'id': str(song.get('id', '')),
    }
    out = str(template or '{name} - {artist}')
    for k, v in vals.items():
        out = out.replace('{' + k + '}', v)
    out = re.sub(r'[\\/:*?"<>|]', '_', out)
    out = re.sub(r'\s+', ' ', out).strip(' .')
    return out[:120] or vals['name']


def ext_for_type(audio_type, url=''):
    t = str(audio_type or '').lower()
    mapping = {'mp3': 'mp3', 'flac': 'flac', 'm4a': 'm4a', 'mp4': 'm4a',
               'aac': 'aac', 'ogg': 'ogg', 'opus': 'opus', 'wav': 'wav'}
    if t in mapping:
        return mapping[t]
    m = re.search(r'\.([a-z0-9]{2,5})(?:\?|$)', str(url or ''), re.I)
    return m.group(1).lower() if m else 'mp3'


def audio_payload_size(path):
    """去掉 ID3 / FLAC 元数据后的音频负载大小，写标签后仍可与接口 size 对比。"""
    try:
        total = os.path.getsize(path)
        with open(path, 'rb') as f:
            head = f.read(10)
        if head[:3] == b'ID3' and len(head) >= 10:
            size = ((head[6] & 0x7f) << 21) | ((head[7] & 0x7f) << 14) | ((head[8] & 0x7f) << 7) | (head[9] & 0x7f)
            return max(0, total - (10 + size + (10 if head[5] & 0x10 else 0)))
        if head[:4] == b'fLaC':
            off = 4
            with open(path, 'rb') as f:
                while True:
                    h = f.read(4)
                    if len(h) < 4:
                        return total
                    last = bool(h[0] & 0x80)
                    ln = (h[1] << 16) | (h[2] << 8) | h[3]
                    f.seek(ln, 1)
                    off += 4 + ln
                    if last or off > 64 * 1024 * 1024:
                        break
            return max(0, total - off)
    except Exception:
        pass
    return os.path.getsize(path)


MUSIC_HOST_RE = re.compile(r'(^|\.)(music\.163\.com|y\.music\.163\.com|m\.music\.163\.com)$', re.I)
SHORT_HOST_RE = re.compile(r'(^|\.)(163cn\.tv|163cn\.link)$', re.I)


def classify_music_url(url_str):
    try:
        u = urllib.parse.urlsplit(url_str)
    except Exception:
        return None
    host = (u.hostname or '').lower()
    if SHORT_HOST_RE.search(host):
        return {'type': 'short', 'id': '', 'url': url_str}
    if not MUSIC_HOST_RE.search(host):
        return None
    hash_path = u.fragment[1:] if u.fragment.startswith('/') else u.fragment
    full = u.path + hash_path + ('?' + u.query if u.query else '')
    m = re.search(r'/(song|playlist|album|artist)/(\d{3,})', full, re.I)
    if m:
        return {'type': m.group(1).lower(), 'id': m.group(2)}
    m = re.search(r'/(song|playlist|album|artist)(?:/|\?|#|$)', full, re.I)
    kind = m.group(1).lower() if m else ''
    m = re.search(r'[?&#](?:song|playlist|album|artist)?[Ii]d=(\d{3,})', full)
    if m:
        return {'type': kind or 'song', 'id': m.group(1)}
    return None


def parse_resources(text):
    """从任意文本中解析歌曲/歌单/专辑/歌手链接、短链、纯 ID 与 song:ID 写法。"""
    out, seen = [], set()

    def push(item):
        if not item or (not item.get('id') and item.get('type') != 'short'):
            return
        key = 'short:' + item['url'] if item['type'] == 'short' else f"{item['type']}:{item['id']}"
        if key in seen:
            return
        seen.add(key)
        out.append(item)

    raw = str(text or '')
    urls = re.findall(r'https?://[^\s"\'<>，。；、）】》]+', raw, re.I)
    rest = raw
    for url in urls:
        cleaned = re.sub(r'[.,;:!?)\]]+$', '', url)
        push(classify_music_url(cleaned))
        rest = rest.replace(url, ' ')
    for token in re.split(r'[\s,，;；|]+', rest):
        if not token:
            continue
        m = re.match(r'^(song|playlist|album|artist)[:：](\d{3,})$', token, re.I)
        if m:
            push({'type': m.group(1).lower(), 'id': m.group(2)})
        elif re.fullmatch(r'\d{3,}', token):
            push({'type': 'song', 'id': token})
    return out


def describe_failure(fail, account, requested):
    if fail.get('network'):
        return f"网络请求失败：{fail.get('message') or '请检查网络连接后重试'}"
    logged_in = bool(account and account.get('loggedIn'))
    profile = (account or {}).get('profile') or {}
    is_vip = bool(profile.get('isVip'))
    code = fail.get('code')
    if not logged_in:
        return '未登录：请先扫码登录已开通黑胶 VIP 的网易云账号（免费歌曲可直接下载）'
    if fail.get('trial'):
        return '仅能获取试听片段：当前账号没有这首歌的完整播放/下载权限，需要黑胶 VIP 或购买数字专辑'
    if code == 404:
        return '暂无版权或已下架：网易云未提供这首歌的音频地址（code 404）'
    if code == -110:
        return ('当前会员等级无法获取「' + quality_label(requested) + '」音质或无下载权限（code -110），可降低音质或升级会员'
                if is_vip else '当前账号无下载权限（code -110）：需要黑胶 VIP 或购买数字专辑')
    if fail.get('fee') == 1 and not is_vip:
        return f'该歌曲需要黑胶 VIP 会员（code {code}）'
    if fail.get('fee') == 4:
        return f'该歌曲属于付费专辑，需要购买专辑或开通 VIP（code {code}）'
    return f'未能获取下载地址（code {code if code is not None else "未知"}）'


# ================================ 客户端 ================================

class NeteaseClient:
    def __init__(self, cookie=None, device=None, onChange=None, base_url=BASE_URL, session=None):
        self.cookie = dict(cookie or {})
        self.device = {**default_device(), **(device or {})}
        self._on_change = onChange if callable(onChange) else (lambda: None)
        self.base_url = base_url
        self.session = session or requests.Session()

    def has_login_cookie(self):
        return bool(self.cookie.get('MUSIC_U'))

    def _cookie_header(self):
        d = self.device
        merged = {
            '__remember_me': 'true',
            'ntes_kaola_ad': '1',
            '_ntes_nuid': d.get('nuid', ''),
            '_ntes_nnid': d.get('nnid', ''),
            'WNMCID': d.get('wnmcid', ''),
            'WEVNSM': '1.0.0',
            **OS_PROFILE,
            'deviceId': d.get('deviceId', ''),
            'NMTID': d.get('nmtid', ''),
            **self.cookie,
        }
        return encode_cookie(merged)

    def _absorb_set_cookies(self, resp):
        changed = False
        for line in resp.raw.headers.getlist('Set-Cookie'):
            pair = line.split(';', 1)[0]
            if '=' not in pair:
                continue
            k, v = pair.split('=', 1)
            k, v = k.strip(), v.strip()
            attrs = line.split(';', 1)[1] if ';' in line else ''
            expired = False
            m = re.search(r'max-age\s*=\s*(-?\d+)', attrs, re.I)
            if m and int(m.group(1)) <= 0:
                expired = True
            m = re.search(r'expires\s*=\s*([^;]+)', attrs, re.I)
            if m and _http_date_expires(m.group(1)):
                expired = True
            if k == 'NMTID' and v:
                if self.device.get('nmtid') != v:
                    self.device['nmtid'] = v
                    changed = True
                continue
            if expired or not v:
                if k in self.cookie:
                    self.cookie.pop(k, None)
                    changed = True
                continue
            if self.cookie.get(k) != v:
                self.cookie[k] = v
                changed = True
        if changed:
            self._on_change()

    def import_cookie_string(self, text):
        parsed = parse_cookie_string(text)
        if not parsed.get('MUSIC_U'):
            raise NeteaseError('Cookie 中缺少 MUSIC_U 字段，请确认复制了完整的已登录 Cookie', 400)
        self.cookie = parsed
        self._on_change()
        return parsed

    def clear_login(self):
        for k in AUTH_COOKIE_KEYS:
            self.cookie.pop(k, None)
        self._on_change()

    def request(self, api_path, data=None, retries=2, cancel_event=None, timeout=20):
        payload = {**(data or {}), 'csrf_token': self.cookie.get('__csrf', ''), 'e_r': False}
        body = urllib.parse.urlencode(weapi(payload))
        path = str(api_path).lstrip('/')
        if path.startswith('api/'):
            path = path[4:]
        url = f'{self.base_url}/weapi/{path}'
        headers = {
            'Content-Type': 'application/x-www-form-urlencoded',
            'User-Agent': UA,
            'Referer': f'{self.base_url}/',
            'Origin': self.base_url,
            'Accept': '*/*',
            'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
            'Cookie': self._cookie_header(),
        }
        last_err = None
        for attempt in range(retries + 1):
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError('cancelled')
            try:
                resp = self.session.post(url, data=body, headers=headers, timeout=timeout)
                self._absorb_set_cookies(resp)
                if resp.status_code >= 500:
                    raise NeteaseError(f'网易云接口返回 HTTP {resp.status_code}', resp.status_code)
                if not resp.ok:
                    raise NeteaseError(f'网易云接口返回 HTTP {resp.status_code}', resp.status_code)
                try:
                    data_json = resp.json()
                except Exception as e:
                    raise NeteaseError('响应不是有效 JSON（可能触发风控或接口变更）', -1) from e
                if isinstance(data_json, dict) and data_json.get('code') == -460:
                    raise NeteaseError('触发网易云风控（-460），请稍后重试，或退出后重新扫码登录', -460, data_json)
                return data_json
            except NeteaseError as e:
                if e.code == -460 or 400 <= e.code < 500:
                    raise
                last_err = e
                if attempt < retries:
                    time.sleep(0.4 * (attempt + 1))
            except requests.RequestException as e:
                last_err = NeteaseError(f'网络请求失败：{e}', -1)
                if attempt < retries:
                    time.sleep(0.4 * (attempt + 1))
        raise last_err or NeteaseError('网络请求失败', -1)

    def get_qr_key(self):
        j = self.request('/api/login/qrcode/unikey', {'type': 3}, retries=0)
        if not j or not j.get('unikey'):
            raise NeteaseError((j or {}).get('message') or '获取登录二维码失败', (j or {}).get('code', -1), j)
        return {'unikey': j['unikey'], 'qrUrl': f'{self.base_url}/login?codekey={urllib.parse.quote(j["unikey"])}', 'expiresIn': 300}

    def check_qr(self, key):
        j = self.request('/api/login/qrcode/client/login', {'key': key, 'type': 3}, retries=0)
        return {'code': int((j or {}).get('code') or 0), 'message': (j or {}).get('message') or ''}

    def get_account(self):
        if not self.has_login_cookie():
            return {'loggedIn': False, 'profile': None}
        try:
            j = self.request('/api/w/nuser/account/get', {}, retries=1)
        except NeteaseError as e:
            if e.code == -460:
                raise
            return {'loggedIn': False, 'profile': None, 'error': e.message if hasattr(e, 'message') else str(e)}
        body = (j or {}).get('data') or j or {}
        profile = body.get('profile') or {}
        account = body.get('account') or {}
        if not profile.get('userId'):
            return {'loggedIn': False, 'profile': None}
        vip_type = int(profile.get('vipType') or account.get('vipType') or 0)
        rights = account.get('vipRights') or profile.get('vipRights') or {}
        red_level = int(rights.get('redVipLevel') or 0)
        return {
            'loggedIn': True,
            'profile': {
                'userId': profile['userId'],
                'nickname': profile.get('nickname', ''),
                'avatarUrl': profile.get('avatarUrl', ''),
                'vipType': vip_type,
                'isVip': vip_type > 0,
                'redVipLevel': red_level,
                'vipLabel': (f'黑胶 VIP · Lv.{red_level}' if red_level else '黑胶 VIP') if vip_type > 0 else '未开通 VIP',
            },
        }

    def search_songs(self, keyword, limit=30, offset=0):
        j = self.request('/api/cloudsearch/pc', {'s': str(keyword or ''), 'type': 1, 'limit': limit, 'offset': offset, 'total': True})
        result = (j or {}).get('result') or {}
        songs = [normalize_song(x) for x in (result.get('songs') or [])]
        songs = [s for s in songs if s.get('id')]
        total = int(result.get('songCount') or len(songs))
        return {'songs': songs, 'total': total, 'hasMore': offset + len(songs) < total and bool(songs)}

    def search_artists(self, keyword, limit=10):
        j = self.request('/api/cloudsearch/pc', {'s': str(keyword or ''), 'type': 100, 'limit': limit, 'offset': 0})
        result = (j or {}).get('result') or {}
        out = []
        for a in result.get('artists') or []:
            out.append({
                'id': str(a.get('id') or ''),
                'name': a.get('name') or '',
                'alias': ' / '.join(a.get('alias') or []) if isinstance(a.get('alias'), list) else str(a.get('alias') or ''),
                'music_size': int(a.get('musicSize') or 0),
                'album_size': int(a.get('albumSize') or 0),
                'page_url': f'{BASE_URL}/#/artist?id={a.get("id")}',
            })
        return out

    def get_song_detail(self, ids):
        unique = []
        seen = set()
        for x in (ids if isinstance(ids, (list, tuple)) else [ids]):
            s = str(x)
            if s.isdigit() and s not in seen:
                seen.add(s)
                unique.append(s)
        out = []
        for i in range(0, len(unique), 300):
            chunk = unique[i:i + 300]
            c = json.dumps([{'id': int(x)} for x in chunk], separators=(',', ':'))
            j = self.request('/api/v3/song/detail', {'c': c})
            for raw in (j or {}).get('songs') or []:
                s = normalize_song(raw)
                if s.get('id'):
                    out.append(s)
        return out

    def get_playlist(self, pid):
        j = self.request('/api/v6/playlist/detail', {'id': int(pid), 'n': 100000, 's': 8})
        pl = (j or {}).get('playlist')
        if not pl:
            raise NeteaseError('歌单不存在、已删除或无权访问', (j or {}).get('code', 404))
        track_ids = [str(t.get('id')) for t in (pl.get('trackIds') or []) if t.get('id')]
        songs = self.get_song_detail(track_ids) if track_ids else [normalize_song(x) for x in (pl.get('tracks') or [])]
        return {
            'info': {'id': str(pl.get('id') or pid), 'name': pl.get('name') or f'歌单 {pid}',
                     'cover': to_https(pl.get('coverImgUrl') or ''), 'trackCount': len(songs)},
            'songs': [s for s in songs if s.get('id')],
        }

    def get_album(self, aid):
        j = self.request(f'/api/v1/album/{int(aid)}', {})
        if not j or not j.get('album'):
            raise NeteaseError('专辑不存在或已下架', (j or {}).get('code', 404))
        album = j['album']
        cover = to_https(album.get('picUrl') or '')
        songs = [normalize_song(x) for x in (j.get('songs') or [])]
        for s in songs:
            if not s.get('cover') and cover:
                s['cover'] = cover
        return {
            'info': {'id': str(album.get('id') or aid), 'name': album.get('name') or f'专辑 {aid}',
                     'cover': cover, 'trackCount': len(songs),
                     'artist': (album.get('artist') or {}).get('name', '')},
            'songs': [s for s in songs if s.get('id')],
        }

    def get_artist_songs(self, aid):
        j = self.request(f'/api/v1/artist/{int(aid)}', {})
        if not j or not j.get('artist'):
            raise NeteaseError('歌手不存在', (j or {}).get('code', 404))
        songs = [normalize_song(x) for x in (j.get('hotSongs') or [])]
        return {
            'info': {'id': str(j['artist'].get('id') or aid), 'name': j['artist'].get('name') or f'歌手 {aid}',
                     'cover': to_https(j['artist'].get('img1v1Url') or ''), 'trackCount': len(songs)},
            'songs': [s for s in songs if s.get('id')],
        }

    def get_lyric(self, sid):
        try:
            j = self.request('/api/song/lyric', {'id': int(sid), 'lv': -1, 'kv': -1, 'tv': -1}, retries=0)
            return ((j or {}).get('lrc') or {}).get('lyric') or ''
        except Exception:
            return ''

    def resolve_redirect(self, url):
        try:
            r = self.session.get(url, headers={'User-Agent': UA}, timeout=12, allow_redirects=True)
            return r.url or url
        except Exception:
            return url

    def fetch_binary(self, url, max_bytes=8 * 1024 * 1024):
        if not url or not re.match(r'^https?://', url, re.I):
            raise NeteaseError('无效的资源地址', 400)
        r = self.session.get(url, headers={'User-Agent': UA, 'Referer': f'{self.base_url}/', 'Accept': 'image/*,*/*'}, timeout=15)
        if not r.ok:
            raise NeteaseError(f'资源下载失败 HTTP {r.status_code}', r.status_code)
        if len(r.content) > max_bytes:
            raise NeteaseError('资源体积过大', 413)
        return {'data': r.content, 'contentType': (r.headers.get('content-type') or '').split(';')[0].strip().lower()}

    def _fetch_url_attempt(self, sid, level, cancel_event=None):
        q = QUALITY_MAP.get(level) or QUALITY_MAP['exhigh']
        j = self.request('/api/song/enhance/player/url/v1',
                         {'ids': f'[{int(sid)}]', 'level': level, 'encodeType': q['encode']},
                         cancel_event=cancel_event)
        item = ((j or {}).get('data') or [{}])[0] or {}
        if item.get('url') and not item.get('freeTrialInfo'):
            return {
                'ok': True, 'url': to_https(item['url']),
                'type': str(item.get('type') or q['encode']).lower(),
                'br': int(item.get('br') or 0), 'size': int(item.get('size') or 0),
                'md5': item.get('md5') or '', 'level': item.get('level') or level,
                'source': 'player', 'fee': item.get('fee'),
            }
        try:
            d = self.request('/api/song/enhance/download/url/v1',
                             {'id': int(sid), 'level': level, 'immerseType': 'c51'},
                             cancel_event=cancel_event)
            data = (d or {}).get('data')
            di = data[0] if isinstance(data, list) and data else data
            if isinstance(di, dict) and di.get('url') and not di.get('freeTrialInfo'):
                return {
                    'ok': True, 'url': to_https(di['url']),
                    'type': str(di.get('type') or q['encode']).lower(),
                    'br': int(di.get('br') or 0), 'size': int(di.get('size') or 0),
                    'md5': di.get('md5') or '', 'level': di.get('level') or level,
                    'source': 'download', 'fee': di.get('fee'),
                }
        except NeteaseError as e:
            if e.code == -460:
                raise
        return {
            'ok': False, 'code': int(item.get('code') or 404),
            'fee': item.get('fee') if isinstance(item.get('fee'), int) else None,
            'trial': bool(item.get('freeTrialInfo')),
            'br': int(item.get('br') or 0), 'raw': item,
        }

    def resolve_song_url(self, sid, level, downgrade=True, account=None, cancel_event=None):
        requested = level if level in QUALITY_MAP else 'exhigh'
        start = max(0, QUALITY_CHAIN.index(requested))
        chain = QUALITY_CHAIN[start:] if downgrade else [requested]
        first_fail = None
        tried = []
        for lv in chain:
            try:
                r = self._fetch_url_attempt(sid, lv, cancel_event=cancel_event)
            except InterruptedError:
                raise
            except NeteaseError as e:
                if e.code == -460:
                    return {'ok': False, 'code': -460, 'message': str(e)}
                if not first_fail:
                    first_fail = {'ok': False, 'code': getattr(e, 'code', -1), 'network': True, 'message': str(e)}
                continue
            tried.append(lv)
            if r['ok']:
                return {**r, 'requestedLevel': requested, 'downgraded': lv != requested, 'tried': tried}
            if not first_fail:
                first_fail = r
            if r['code'] == 404 and not r['trial']:
                break
        if not account:
            try:
                account = self.get_account()
            except Exception:
                account = {'loggedIn': self.has_login_cookie(), 'profile': None}
        return {
            'ok': False, 'code': (first_fail or {}).get('code', 404),
            'trial': bool((first_fail or {}).get('trial')),
            'fee': (first_fail or {}).get('fee'),
            'message': describe_failure(first_fail or {}, account or {}, requested),
        }


# ================================ 下载队列 ================================

DEFAULT_SETTINGS = {
    'quality': 'lossless',
    'concurrency': 2,
    'naming': '{name} - {artist}',
    'writeTags': True,
    'saveLyric': True,
    'downloadDir': '',
}
NON_TERMINAL = ('queued', 'resolving', 'downloading', 'tagging')
RESUMABLE = ('paused', 'error', 'cancelled')


def _task_id():
    return 't_' + str(int(time.time() * 1000)) + '_' + secrets.token_hex(3)


class Downloader:
    """并发下载队列：.part + Range 续传、大小校验、原子转正、标签/封面/歌词落地。"""

    def __init__(self, client, state_file, on_task=None, on_tasks=None, on_files_added=None):
        self.client = client
        self.state_file = state_file
        self.on_task = on_task
        self.on_tasks = on_tasks
        self.on_files_added = on_files_added
        self.lock = threading.RLock()
        self.state = {'cookie': {}, 'device': {}, 'settings': dict(DEFAULT_SETTINGS), 'tasks': []}
        self.active = {}  # task_id -> {'cancel': Event, 'pause': Event, 'reuse_path': str}
        self.reserved_paths = {}  # task_id -> abs path
        self._last_emit = {}
        self._load()
        self.client.cookie = dict(self.state.get('cookie') or {})
        self.client.device = {**default_device(), **(self.state.get('device') or {})}
        self.client._on_change = self._sync_client_state

    def _sync_client_state(self):
        with self.lock:
            self.state['cookie'] = dict(self.client.cookie)
            self.state['device'] = dict(self.client.device)
        self.save()

    def _load(self):
        try:
            with open(self.state_file, 'r', encoding='utf-8') as f:
                data = json.load(f)
            if isinstance(data, dict):
                self.state.update({k: data[k] for k in ('cookie', 'device', 'settings', 'tasks') if k in data})
        except Exception:
            pass
        settings = dict(DEFAULT_SETTINGS)
        settings.update(self.state.get('settings') or {})
        self.state['settings'] = settings
        tasks = self.state.get('tasks') or []
        if not isinstance(tasks, list):
            tasks = []
        for t in tasks:
            t.setdefault('song', {'id': '', 'name': '', 'artist': '', 'album': '', 'cover': '', 'duration': 0})
            t['speed'] = 0
            t.setdefault('attempts', 0)
            if t.get('status') in NON_TERMINAL:
                t['status'] = 'paused'
                t['message'] = '应用重启后已暂停，点击继续恢复下载'
        self.state['tasks'] = tasks

    def save(self):
        try:
            with self.lock:
                data = json.dumps(self.state, ensure_ascii=False, indent=1)
            directory = os.path.dirname(self.state_file)
            if directory:
                os.makedirs(directory, exist_ok=True)
            tmp = self.state_file + '.tmp'
            with open(tmp, 'w', encoding='utf-8', newline='\n') as f:
                f.write(data)
            os.replace(tmp, self.state_file)
        except Exception:
            pass

    def settings(self):
        return dict(self.state['settings'])

    def update_settings(self, **kwargs):
        with self.lock:
            for k, v in kwargs.items():
                if k in DEFAULT_SETTINGS and v is not None:
                    self.state['settings'][k] = v
        self.save()
        if 'concurrency' in kwargs:
            self.pump()

    def snapshot(self):
        with self.lock:
            return [dict(t) for t in self.state['tasks']]

    def stats(self):
        with self.lock:
            out = {'total': len(self.state['tasks'])}
            for t in self.state['tasks']:
                s = t.get('status', 'queued')
                out[s] = out.get(s, 0) + 1
            out['active'] = sum(out.get(k, 0) for k in ('resolving', 'downloading', 'tagging'))
            return out

    def _emit_task(self, task, force=False):
        now = time.time()
        last = self._last_emit.get(task['id'], 0)
        if not force and now - last < 0.2:
            return
        self._last_emit[task['id']] = now
        if self.on_task:
            try:
                self.on_task(dict(task))
            except Exception:
                pass

    def _emit_tasks(self):
        if self.on_tasks:
            try:
                self.on_tasks()
            except Exception:
                pass

    def get_task(self, tid):
        with self.lock:
            return next((t for t in self.state['tasks'] if t['id'] == tid), None)

    def add_tasks(self, songs, quality=None):
        q = quality if quality in QUALITY_MAP else self.settings().get('quality', 'lossless')
        created = []
        with self.lock:
            for raw in songs or []:
                song = self._normalize_song(raw)
                if not song:
                    continue
                dup = next((t for t in self.state['tasks']
                            if t.get('song', {}).get('id') == song['id'] and t.get('quality') == q
                            and t.get('status') not in (*RESUMABLE, 'done', 'skipped')), None)
                if dup:
                    created.append(dict(dup))
                    continue
                task = {
                    'id': _task_id(), 'song': song, 'quality': q, 'status': 'queued',
                    'progress': 0, 'received': 0, 'total': 0, 'speed': 0,
                    'message': '', 'error': '', 'note': '', 'filePath': '', 'fileName': '',
                    'actualType': '', 'actualLevel': '', 'actualBr': 0, 'source': '',
                    'attempts': 0, 'createdAt': time.time(), 'startedAt': 0, 'finishedAt': 0,
                }
                self.state['tasks'].append(task)
                created.append(dict(task))
            self.save()
        if created:
            self._emit_tasks()
            self.pump()
        return created

    @staticmethod
    def _normalize_song(raw):
        if not isinstance(raw, dict):
            return None
        sid = str(raw.get('id') or '').strip()
        if not re.fullmatch(r'\d{3,}', sid):
            return None
        cover = raw.get('cover', '')
        if not isinstance(cover, str) or not re.match(r'^https?://', cover, re.I):
            cover = ''
        return {
            'id': sid,
            'name': str(raw.get('name') or f'歌曲 {sid}')[:200],
            'artist': str(raw.get('artist') or '未知歌手')[:200],
            'album': str(raw.get('album') or '')[:200],
            'cover': cover,
            'duration': int(raw.get('duration') or 0),
            'fee': int(raw.get('fee') or 0),
        }

    def pump(self):
        with self.lock:
            limit = max(1, min(5, int(self.settings().get('concurrency') or 2)))
            while len(self.active) < limit:
                nxt = next((t for t in self.state['tasks'] if t.get('status') == 'queued'), None)
                if not nxt:
                    break
                entry = {'cancel': threading.Event(), 'pause': threading.Event(), 'reuse_path': ''}
                self.active[nxt['id']] = entry
                nxt['status'] = 'resolving'
                nxt['message'] = '正在解析下载地址…'
                nxt['error'] = ''
                nxt['speed'] = 0
                nxt['attempts'] = int(nxt.get('attempts') or 0) + 1
                if not nxt.get('startedAt'):
                    nxt['startedAt'] = time.time()
                self._emit_task(nxt, True)
                threading.Thread(target=self._run, args=(nxt, entry), daemon=True).start()

    def pause_task(self, tid):
        with self.lock:
            entry = self.active.get(tid)
            if entry:
                entry['pause'].set()
                return self.get_task(tid)
            t = self.get_task(tid)
            if t and t.get('status') == 'queued':
                t['status'] = 'paused'
                t['message'] = '已暂停'
                self.save()
                self._emit_task(t, True)
                self._emit_tasks()
            return t

    def resume_task(self, tid):
        with self.lock:
            t = self.get_task(tid)
            if not t or t.get('status') not in RESUMABLE:
                return t
            if t['status'] == 'cancelled':
                t['filePath'] = ''
                t['fileName'] = ''
                t['received'] = 0
                t['total'] = 0
                t['attempts'] = 0
            t['status'] = 'queued'
            t['error'] = ''
            t['message'] = ''
            t['speed'] = 0
            t['finishedAt'] = 0
            t['_resume'] = True
            self.save()
            self._emit_task(t, True)
            self._emit_tasks()
        self.pump()
        return t

    def cancel_task(self, tid):
        with self.lock:
            entry = self.active.get(tid)
            if entry:
                entry['cancel'].set()
                return self.get_task(tid)
            t = self.get_task(tid)
            if not t:
                return None
            if t.get('status') in ('queued', 'paused', 'error'):
                if t.get('filePath'):
                    try:
                        os.remove(t['filePath'] + '.part')
                    except OSError:
                        pass
                t.update({'status': 'cancelled', 'message': '已取消', 'error': '', 'note': '',
                          'progress': 0, 'received': 0, 'total': 0, 'speed': 0,
                          'filePath': '', 'fileName': ''})
                self.save()
                self._emit_task(t, True)
                self._emit_tasks()
            return t

    def retry_task(self, tid):
        t = self.get_task(tid)
        if t and t.get('status') == 'error':
            t['filePath'] = ''
            t['fileName'] = ''
            t['received'] = 0
            t['total'] = 0
            t['attempts'] = 0
            return self.resume_task(tid)
        return t

    def remove_task(self, tid):
        with self.lock:
            entry = self.active.get(tid)
            if entry:
                entry['cancel'].set()
            before = len(self.state['tasks'])
            self.state['tasks'] = [t for t in self.state['tasks'] if t['id'] != tid]
            self.reserved_paths.pop(tid, None)
            self._last_emit.pop(tid, None)
            if len(self.state['tasks']) == before:
                return False
            self.save()
        self._emit_tasks()
        return True

    def clear_finished(self):
        with self.lock:
            before = len(self.state['tasks'])
            self.state['tasks'] = [t for t in self.state['tasks']
                                   if t.get('status') not in ('done', 'skipped', 'cancelled') or t['id'] in self.active]
            if len(self.state['tasks']) == before:
                return 0
            self.save()
        self._emit_tasks()
        return before - len(self.state['tasks'])

    def pause_all(self):
        for tid in list(self.active):
            self.pause_task(tid)
        with self.lock:
            for t in self.state['tasks']:
                if t.get('status') == 'queued':
                    t['status'] = 'paused'
                    t['message'] = '已暂停'
            self.save()
        self._emit_tasks()

    def resume_all(self):
        with self.lock:
            tids = [t['id'] for t in self.state['tasks'] if t.get('status') == 'paused']
        for tid in tids:
            self.resume_task(tid)

    def shutdown(self):
        for entry in list(self.active.values()):
            entry['pause'].set()
        time.sleep(0.3)
        with self.lock:
            for t in self.state['tasks']:
                if t['id'] in self.active:
                    t['status'] = 'paused'
                    t['speed'] = 0
                    t['message'] = '应用已退出，点击继续恢复下载'
            self.active.clear()
        self.save()

    def _run(self, task, entry):
        stopped = 'pause' if entry['pause'].is_set() else ('cancel' if entry['cancel'].is_set() else '')
        try:
            self._run_inner(task, entry)
        except Exception as e:
            with self.lock:
                task['status'] = 'error'
                task['error'] = str(e)
                task['speed'] = 0
            self._emit_task(task, True)
        finally:
            with self.lock:
                self.reserved_paths.pop(task['id'], None)
                self.active.pop(task['id'], None)
                self._emit_task(task, True)
            self.save()
            self._emit_tasks()
            self.pump()

    def _check_abort(self, entry):
        if entry['cancel'].is_set():
            raise InterruptedError('cancel')
        if entry['pause'].is_set():
            raise InterruptedError('pause')

    def _run_inner(self, task, entry):
        try:
            res = self.client.resolve_song_url(task['song']['id'], task['quality'],
                                               cancel_event=entry['cancel'])
            self._check_abort(entry)
            if not res or not res.get('ok'):
                with self.lock:
                    task.update({'status': 'error', 'error': (res or {}).get('message') or '无法获取下载地址',
                                 'message': '', 'progress': 0, 'speed': 0})
                self._emit_task(task, True)
                return

            with self.lock:
                task['actualType'] = res.get('type', '')
                task['actualLevel'] = res.get('level', '')
                task['actualBr'] = res.get('br', 0)
                task['source'] = res.get('source', '')
                task['note'] = (f"所选「{quality_label(res.get('requestedLevel'))}」不可用，已自动降级为「{quality_label(res.get('level'))}」"
                                if res.get('downgraded') else '')

            settings = self.settings()
            out_dir = settings.get('downloadDir')
            if not out_dir:
                raise NeteaseError('请先设置下载保存目录', 400)
            os.makedirs(out_dir, exist_ok=True)
            ext = ext_for_type(res.get('type'), res.get('url'))

            allocated = None
            reuse = task.get('_resume') and task.get('filePath')
            task.pop('_resume', None)
            with self.lock:
                if reuse and os.path.splitext(reuse)[1].lstrip('.').lower() == ext:
                    try:
                        if os.path.getsize(reuse + '.part') > 0:
                            self.reserved_paths[task['id']] = reuse
                            allocated = {'filePath': reuse, 'existsSame': False}
                    except OSError:
                        pass
                if not allocated:
                    allocated = self._allocate_path(task, ext, int(res.get('size') or 0), out_dir, settings)
                task['filePath'] = allocated['filePath']
                task['fileName'] = os.path.basename(allocated['filePath'])
            self._check_abort(entry)

            if allocated['existsSame']:
                with self.lock:
                    task.update({'status': 'skipped', 'progress': 100, 'message': '文件已存在，已跳过',
                                 'received': int(res.get('size') or 0), 'total': int(res.get('size') or 0),
                                 'speed': 0, 'finishedAt': time.time()})
                self._emit_task(task, True)
                return

            self._download(task, res, entry)
            self._check_abort(entry)

            if settings.get('writeTags', True):
                with self.lock:
                    task['status'] = 'tagging'
                    task['message'] = '正在写入歌曲信息…'
                    task['speed'] = 0
                self._emit_task(task, True)
                try:
                    self._write_tags(task)
                    task['total'] = os.path.getsize(task['filePath'])
                except Exception as e:
                    task['note'] = '；'.join(x for x in (task.get('note'), f'标签写入失败（不影响播放）：{e}') if x)

            if settings.get('saveLyric', True):
                try:
                    lrc = self.client.get_lyric(task['song']['id'])
                    if lrc and lrc.strip():
                        lrc_path = os.path.splitext(task['filePath'])[0] + '.lrc'
                        with open(lrc_path, 'w', encoding='utf-8', newline='\n') as f:
                            f.write(lrc)
                except Exception:
                    pass

            with self.lock:
                task.update({'status': 'done', 'progress': 100, 'speed': 0, 'message': '',
                             'error': '', 'received': task.get('total') or task.get('received'),
                             'finishedAt': time.time()})
            self._emit_task(task, True)
            if self.on_files_added:
                try:
                    self.on_files_added(out_dir)
                except Exception:
                    pass
        except InterruptedError as e:
            kind = str(e)
            with self.lock:
                if kind == 'cancel':
                    if task.get('filePath'):
                        try:
                            os.remove(task['filePath'] + '.part')
                        except OSError:
                            pass
                    task.update({'status': 'cancelled', 'message': '已取消', 'error': '', 'note': '',
                                 'progress': 0, 'received': 0, 'total': 0, 'speed': 0,
                                 'filePath': '', 'fileName': ''})
                else:
                    task['status'] = 'paused'
                    task['speed'] = 0
                    task['message'] = '已暂停，点击继续恢复下载' if task.get('filePath') else '已暂停'
            self._emit_task(task, True)

    def _allocate_path(self, task, ext, expected_size, out_dir, settings):
        base = format_filename(settings.get('naming'), task['song'])
        ref_size = None
        for old in reversed(self.state['tasks']):
            if (old.get('song', {}).get('id') == task['song']['id']
                    and old.get('quality') == task['quality'] and old.get('audioSize')):
                ref_size = int(old['audioSize'])
                break
        for i in range(1, 1000):
            name = f'{base}.{ext}' if i == 1 else f'{base} ({i}).{ext}'
            full = os.path.join(out_dir, name)
            if full in self.reserved_paths.values():
                continue
            self.reserved_paths[task['id']] = full
            if os.path.isfile(full):
                if expected_size and os.path.getsize(full) == expected_size:
                    return {'filePath': full, 'existsSame': True}
                try:
                    payload = audio_payload_size(full)
                except Exception:
                    payload = -1
                if payload > 0 and ref_size and payload == ref_size:
                    return {'filePath': full, 'existsSame': True}
                if payload > 0 and expected_size and abs(payload - expected_size) <= 4096:
                    return {'filePath': full, 'existsSame': True}
                continue
            if os.path.exists(full):
                continue
            return {'filePath': full, 'existsSame': False}
        raise NeteaseError('无法生成可用的文件名（同目录同名文件过多）', 500)

    def _download(self, task, res, entry):
        part = task['filePath'] + '.part'
        expected = int(res.get('size') or 0)
        try:
            start = os.path.getsize(part)
        except OSError:
            start = 0
        url = res['url']
        headers = {'User-Agent': UA, 'Referer': f'{self.client.base_url}/', 'Accept': '*/*'}

        if not (expected and start == expected):
            if start > 0:
                headers['Range'] = f'bytes={start}-'
            resp = self.client.session.get(url, headers=headers, stream=True, timeout=(15, 60))
            if resp.status_code == 416 and start > 0:
                resp.close()
                try:
                    os.remove(part)
                except OSError:
                    pass
                start = 0
                headers.pop('Range', None)
                resp = self.client.session.get(url, headers=headers, stream=True, timeout=(15, 60))
            if not resp.ok:
                resp.close()
                raise NeteaseError(f'下载失败：HTTP {resp.status_code}', resp.status_code)
            append = start > 0 and resp.status_code == 206
            received = start if append else 0
            total = expected
            if not total:
                cr = resp.headers.get('content-range') or ''
                m = re.search(r'/(\d+)\s*$', cr)
                total = int(m.group(1)) if m else (int(resp.headers.get('content-length') or 0) + received)
            with self.lock:
                task.update({'status': 'downloading', 'total': total, 'received': received,
                             'progress': min(99.9, round(received / total * 100, 1)) if total else 0,
                             'message': '', 'speed': 0})
            self._emit_task(task, True)
            last_time, last_bytes = time.time(), received
            try:
                with open(part, 'ab' if append else 'wb') as f:
                    for chunk in resp.iter_content(chunk_size=16 * 1024):
                        self._check_abort(entry)
                        if not chunk:
                            continue
                        f.write(chunk)
                        received += len(chunk)
                        now = time.time()
                        if now - last_time >= 0.25:
                            with self.lock:
                                task['speed'] = round((received - last_bytes) * 1000 / (now - last_time))
                                task['received'] = received
                                task['total'] = total
                                task['progress'] = min(99.9, round(received / total * 100, 1)) if total else 0
                            last_time, last_bytes = now, received
                            self._emit_task(task)
            finally:
                resp.close()
            with self.lock:
                task['received'] = received
                if not task.get('total'):
                    task['total'] = total
        self._check_abort(entry)
        try:
            final_size = os.path.getsize(part)
        except OSError:
            final_size = 0
        expect_size = expected or int(task.get('total') or 0)
        if not final_size:
            raise NeteaseError('下载失败：未收到音频数据', 500)
        if expect_size and final_size != expect_size:
            if final_size < expect_size:
                with self.lock:
                    task['received'] = final_size
                    task['total'] = expect_size
                raise NeteaseError(f'下载不完整（{final_size} / {expect_size} 字节），可点击重试继续下载', 500)
            try:
                os.remove(part)
            except OSError:
                pass
            raise NeteaseError(f'文件大小校验失败（期望 {expect_size} 字节，实际 {final_size} 字节）', 500)
        os.replace(part, task['filePath'])
        try:
            raw_payload = audio_payload_size(task['filePath'])
        except Exception:
            raw_payload = final_size
        with self.lock:
            task['total'] = final_size
            task['received'] = final_size
            task['audioSize'] = raw_payload

    def _write_tags(self, task):
        path = task['filePath']
        song = task['song']
        cover = None
        if song.get('cover'):
            try:
                c = self.client.fetch_binary(song['cover'], 6 * 1024 * 1024)
                if c and c.get('data') and len(c['data']) > 100:
                    cover = c['data']
            except Exception:
                pass
        audio_tags.write_tags(path, title=song.get('name', ''), artist=song.get('artist', ''),
                              album=song.get('album', ''))
        if cover:
            try:
                audio_tags.set_cover(path, cover)
            except audio_tags.TagError:
                pass

"""统一音频标签读写层：让音乐库、编辑、批量功能不再只认 MP3。

支持格式：
  MP3 / WAV / AIFF / AAC → ID3（WAV、AIFF 走容器里的 ID3 chunk）
  FLAC                  → Vorbis Comment + PICTURE
  M4A / MP4             → iTunes atoms
  OGG / OPUS            → Vorbis Comment
  WMA (ASF)             → ASF 属性
  APE / WV (WavPack)    → APEv2

对外只暴露按路径操作的小函数，失败/不支持时抛 TagError 或返回空值，调用方无需关心底层库。
"""
import base64
import os

from mutagen.id3 import ID3, TIT2, TPE1, TALB, TCON, APIC, USLT, ID3NoHeaderError

ID3_EXTS = {'.mp3', '.wav', '.aiff', '.aif', '.aac'}
FLAC_EXTS = {'.flac'}
MP4_EXTS = {'.m4a', '.mp4', '.m4b'}
OGG_EXTS = {'.ogg', '.oga', '.opus'}
ASF_EXTS = {'.wma', '.asf'}
APE_EXTS = {'.ape', '.wv'}

# 音乐库可读取的音频格式（顺序不影响扫描，仅用于判断）
LIBRARY_EXTS = ID3_EXTS | FLAC_EXTS | MP4_EXTS | OGG_EXTS | ASF_EXTS | APE_EXTS

# 浏览器 <audio> 能直接播放的格式
PLAYABLE_EXTS = {'.mp3', '.flac', '.m4a', '.wav', '.ogg', '.opus', '.aac', '.webm'}

MIME_TYPES = {
    '.mp3': 'audio/mpeg', '.flac': 'audio/flac', '.m4a': 'audio/mp4', '.mp4': 'audio/mp4',
    '.wav': 'audio/wav', '.ogg': 'audio/ogg', '.oga': 'audio/ogg', '.opus': 'audio/ogg',
    '.aac': 'audio/aac', '.wma': 'audio/x-ms-wma', '.ape': 'audio/ape', '.wv': 'audio/wavpack',
    '.aiff': 'audio/aiff', '.aif': 'audio/aiff',
}

# 能内嵌封面的格式
COVER_EXTS = {'.mp3', '.wav', '.aiff', '.aif', '.aac', '.flac', '.m4a', '.mp4', '.m4b', '.ape', '.wv'}
# 能内嵌歌词的格式
LYRIC_EXTS = {'.mp3', '.wav', '.aiff', '.aif', '.aac', '.flac', '.m4a', '.mp4', '.m4b',
              '.ogg', '.oga', '.opus', '.wma', '.asf', '.ape', '.wv'}


class TagError(Exception):
    """标签写入失败（格式不支持或文件损坏 / 被占用）。"""


def ext_of(path):
    return os.path.splitext(path)[1].lower()


def is_library_audio(path):
    return ext_of(path) in LIBRARY_EXTS


def is_playable(path):
    return ext_of(path) in PLAYABLE_EXTS


def can_cover(path):
    return ext_of(path) in COVER_EXTS


def can_lyric(path):
    return ext_of(path) in LYRIC_EXTS


def guess_mime(data):
    if data[:8] == b'\x89PNG\r\n\x1a\n':
        return 'image/png'
    if data[:2] == b'\xff\xd8':
        return 'image/jpeg'
    if data[:4] == b'RIFF' and data[8:12] == b'WEBP':
        return 'image/webp'
    if data[:3] == b'GIF':
        return 'image/gif'
    return 'image/jpeg'


def _text(v):
    if v is None:
        return ''
    if isinstance(v, (list, tuple)):
        return ' / '.join(str(x) for x in v if x is not None).strip()
    return str(v).strip()


# ================= 各格式的打开与保存 =================
def _open_mp3(path, create=False):
    from mutagen.mp3 import MP3
    m = MP3(path)
    if m.tags is None and create:
        m.add_tags()
    return m


def _open_wave(path, create=False):
    from mutagen.wave import WAVE
    m = WAVE(path)
    if m.tags is None and create:
        m.add_tags()
    return m


def _open_aiff(path, create=False):
    from mutagen.aiff import AIFF
    m = AIFF(path)
    if m.tags is None and create:
        m.add_tags()
    return m


def _open_raw_id3(path, create=False):
    """裸 AAC：用 ID3 直接挂在文件头。读写都走 mutagen.id3.ID3。"""
    try:
        return ID3(path)
    except ID3NoHeaderError:
        if not create:
            return None
        t = ID3()
        return t


def _save_id3_wrapper(wrapper, path):
    wrapper.save()


def _open_flac(path):
    from mutagen.flac import FLAC
    return FLAC(path)


def _open_mp4(path):
    from mutagen.mp4 import MP4
    return MP4(path)


def _open_ogg(path):
    ext = ext_of(path)
    if ext == '.opus':
        from mutagen.oggopus import OggOpus
        return OggOpus(path)
    from mutagen.oggvorbis import OggVorbis
    return OggVorbis(path)


def _open_asf(path):
    from mutagen.asf import ASF
    return ASF(path)


def _open_ape(path):
    from mutagen.apev2 import APEv2, APENoHeaderError
    try:
        return APEv2(path), False
    except APENoHeaderError:
        return APEv2(), True


# ================= 标签读写 =================
def read_tags(path):
    """读取通用标签字段：title / artist / album / genre / lyrics。任何异常都吞掉返回空值。"""
    out = {'title': '', 'artist': '', 'album': '', 'genre': '', 'lyrics': ''}
    ext = ext_of(path)
    try:
        if ext == '.mp3':
            m = _open_mp3(path)
            tags = m.tags
            if tags is None:
                return out
            for key, fid in (('title', 'TIT2'), ('artist', 'TPE1'), ('album', 'TALB'), ('genre', 'TCON')):
                fr = tags.get(fid)
                if fr is not None:
                    out[key] = _text(getattr(fr, 'text', ''))
            us = tags.getall('USLT')
            if us:
                out['lyrics'] = (us[0].text or '').strip()
            return out
        if ext in ('.wav', '.aiff', '.aif', '.aac'):
            if ext == '.aac':
                tags = _open_raw_id3(path, create=False)
            elif ext == '.wav':
                tags = _open_wave(path).tags
            else:
                tags = _open_aiff(path).tags
            if tags is None:
                return out
            for key, fid in (('title', 'TIT2'), ('artist', 'TPE1'), ('album', 'TALB'), ('genre', 'TCON')):
                fr = tags.get(fid)
                if fr is not None:
                    out[key] = _text(getattr(fr, 'text', ''))
            us = tags.getall('USLT')
            if us:
                out['lyrics'] = (us[0].text or '').strip()
            return out
        if ext == '.flac':
            m = _open_flac(path)
            for key, tag in (('title', 'title'), ('artist', 'artist'), ('album', 'album'), ('genre', 'genre')):
                out[key] = _text(m.get(tag, ''))
            for lk in ('lyrics', 'unsyncedlyrics'):
                if m.get(lk):
                    out['lyrics'] = _text(m.get(lk)).strip()
                    break
            return out
        if ext in MP4_EXTS:
            m = _open_mp4(path)
            for key, atom in (('title', '\xa9nam'), ('artist', '\xa9ART'), ('album', '\xa9alb'),
                              ('genre', '\xa9gen'), ('lyrics', '\xa9lyr')):
                out[key] = _text(m.get(atom, ''))
            return out
        if ext in OGG_EXTS:
            m = _open_ogg(path)
            for key, tag in (('title', 'title'), ('artist', 'artist'), ('album', 'album'), ('genre', 'genre')):
                out[key] = _text(m.get(tag, ''))
            for lk in ('lyrics', 'unsyncedlyrics'):
                if m.get(lk):
                    out['lyrics'] = _text(m.get(lk)).strip()
                    break
            return out
        if ext in ASF_EXTS:
            m = _open_asf(path)
            for key, tag in (('title', 'Title'), ('artist', 'Author'), ('album', 'WM/AlbumTitle'),
                             ('genre', 'WM/Genre'), ('lyrics', 'WM/Lyrics')):
                val = m.tags.get(tag) if m.tags else None
                out[key] = _text(val)
            return out
        if ext in APE_EXTS:
            tag, _is_new = _open_ape(path)
            for key, k in (('title', 'Title'), ('artist', 'Artist'), ('album', 'Album'),
                           ('genre', 'Genre'), ('lyrics', 'Lyrics')):
                out[key] = _text(tag.get(k, ''))
            return out
    except Exception:
        return out
    return out


def _set_id3_fields(tags, fields):
    frame_map = (('title', TIT2), ('artist', TPE1), ('album', TALB), ('genre', TCON))
    for key, cls in frame_map:
        if key not in fields or fields[key] is None:
            continue
        val = str(fields[key]).strip()
        if val:
            tags.add(cls(encoding=3, text=val))
        else:
            tags.delall(cls.__name__ if hasattr(cls, '__name__') else cls)


def write_tags(path, **fields):
    """写入 title / artist / album / genre；传 None 表示不改，传 '' 表示清空该字段。失败抛 TagError。"""
    ext = ext_of(path)
    try:
        if ext == '.mp3':
            m = _open_mp3(path, create=True)
            _set_id3_fields(m.tags, fields)
            m.save(v2_version=3)
            return
        if ext == '.wav':
            m = _open_wave(path, create=True)
            _set_id3_fields(m.tags, fields)
            m.save()
            return
        if ext in ('.aiff', '.aif'):
            m = _open_aiff(path, create=True)
            _set_id3_fields(m.tags, fields)
            m.save()
            return
        if ext == '.aac':
            tags = _open_raw_id3(path, create=True)
            _set_id3_fields(tags, fields)
            tags.save(path)
            return
        if ext == '.flac':
            m = _open_flac(path)
            for key in ('title', 'artist', 'album', 'genre'):
                if key not in fields or fields[key] is None:
                    continue
                val = str(fields[key]).strip()
                if val:
                    m[key] = [val]
                elif key in m:
                    del m[key]
            m.save()
            return
        if ext in MP4_EXTS:
            m = _open_mp4(path)
            atoms = {'title': '\xa9nam', 'artist': '\xa9ART', 'album': '\xa9alb', 'genre': '\xa9gen'}
            for key, atom in atoms.items():
                if key not in fields or fields[key] is None:
                    continue
                val = str(fields[key]).strip()
                if val:
                    m[atom] = [val]
                elif atom in m:
                    del m[atom]
            m.save()
            return
        if ext in OGG_EXTS:
            m = _open_ogg(path)
            for key in ('title', 'artist', 'album', 'genre'):
                if key not in fields or fields[key] is None:
                    continue
                val = str(fields[key]).strip()
                if val:
                    m[key] = [val]
                elif key in m:
                    del m[key]
            m.save()
            return
        if ext in ASF_EXTS:
            from mutagen.asf import ASFValue
            m = _open_asf(path)
            keymap = {'title': 'Title', 'artist': 'Author', 'album': 'WM/AlbumTitle', 'genre': 'WM/Genre'}
            for key, tag in keymap.items():
                if key not in fields or fields[key] is None:
                    continue
                val = str(fields[key]).strip()
                if val:
                    m.tags[tag] = [ASFValue(val, 0)]
                elif tag in m.tags:
                    del m.tags[tag]
            m.save()
            return
        if ext in APE_EXTS:
            tag, is_new = _open_ape(path)
            keymap = {'title': 'Title', 'artist': 'Artist', 'album': 'Album', 'genre': 'Genre'}
            for key, k in keymap.items():
                if key not in fields or fields[key] is None:
                    continue
                val = str(fields[key]).strip()
                if val:
                    tag[k] = val
                elif k in tag:
                    del tag[k]
            if is_new:
                tag.save(path)
            else:
                tag.save()
            return
    except TagError:
        raise
    except Exception as e:
        raise TagError(str(e)) from e
    raise TagError(f'不支持写入标签的格式：{ext or path}')


# ================= 封面 =================
def get_cover(path):
    """返回 (bytes, mime)；没有封面或读取失败返回 (b'', '')。"""
    ext = ext_of(path)
    try:
        if ext in ('.mp3', '.wav', '.aiff', '.aif', '.aac'):
            if ext == '.mp3':
                tags = _open_mp3(path).tags
            elif ext == '.aac':
                tags = _open_raw_id3(path, create=False)
            elif ext == '.wav':
                tags = _open_wave(path).tags
            else:
                tags = _open_aiff(path).tags
            if tags is None:
                return b'', ''
            apic = tags.getall('APIC')
            if apic:
                frame = apic[0]
                return bytes(frame.data), frame.mime or guess_mime(bytes(frame.data))
            return b'', ''
        if ext == '.flac':
            m = _open_flac(path)
            if m.pictures:
                pic = m.pictures[0]
                return bytes(pic.data), pic.mime or guess_mime(bytes(pic.data))
            return b'', ''
        if ext in MP4_EXTS:
            m = _open_mp4(path)
            covr = m.get('covr') or []
            if covr:
                data = bytes(covr[0])
                return data, guess_mime(data)
            return b'', ''
        if ext in APE_EXTS:
            tag, _is_new = _open_ape(path)
            item = tag.get('Cover Art (Front)')
            if item is None:
                return b'', ''
            raw = item.value
            if isinstance(raw, str):
                raw = raw.encode('latin-1', 'ignore')
            pos = raw.find(b'\x00')
            data = raw[pos + 1:] if pos >= 0 else raw
            return data, guess_mime(data)
        return b'', ''
    except Exception:
        return b'', ''


def set_cover(path, img_data):
    """替换封面（只保留一张）。不支持的格式抛 TagError。"""
    ext = ext_of(path)
    mime = guess_mime(img_data)
    try:
        if ext in ('.mp3', '.wav', '.aiff', '.aif', '.aac'):
            if ext == '.mp3':
                m = _open_mp3(path, create=True)
                tags = m.tags
            elif ext == '.aac':
                m = _open_raw_id3(path, create=True)
                tags = m
            elif ext == '.wav':
                m = _open_wave(path, create=True)
                tags = m.tags
            else:
                m = _open_aiff(path, create=True)
                tags = m.tags
            tags.delall('APIC')
            tags.add(APIC(encoding=3, mime=mime, type=3, desc='Cover', data=img_data))
            if ext == '.aac':
                m.save(path)
            elif ext == '.mp3':
                m.save(v2_version=3)
            else:
                m.save()
            return
        if ext == '.flac':
            from mutagen.flac import Picture
            m = _open_flac(path)
            m.clear_pictures()
            pic = Picture()
            pic.type = 3
            pic.mime = mime
            pic.desc = 'Cover'
            pic.data = img_data
            m.add_picture(pic)
            m.save()
            return
        if ext in MP4_EXTS:
            from mutagen.mp4 import MP4Cover
            m = _open_mp4(path)
            fmt = MP4Cover.FORMAT_PNG if mime == 'image/png' else MP4Cover.FORMAT_JPEG
            m['covr'] = [MP4Cover(img_data, imageformat=fmt)]
            m.save()
            return
        if ext in APE_EXTS:
            from mutagen.apev2 import APEBinaryValue
            tag, is_new = _open_ape(path)
            tag['Cover Art (Front)'] = APEBinaryValue(b'Cover.jpg\x00' + img_data)
            if is_new:
                tag.save(path)
            else:
                tag.save()
            return
    except TagError:
        raise
    except Exception as e:
        raise TagError(str(e)) from e
    raise TagError(f'该格式不支持内嵌封面：{ext or path}')


# ================= 内嵌歌词 =================
def get_lyrics(path):
    return read_tags(path).get('lyrics', '')


def set_lyrics(path, lyric):
    """写入内嵌歌词；不支持的格式抛 TagError。"""
    ext = ext_of(path)
    try:
        if ext == '.mp3':
            m = _open_mp3(path, create=True)
            m.tags.delall('USLT')
            m.tags.add(USLT(encoding=3, lang='chi', desc='', text=lyric))
            m.save(v2_version=3)
            return
        if ext in ('.wav', '.aiff', '.aif'):
            m = _open_wave(path, create=True) if ext == '.wav' else _open_aiff(path, create=True)
            m.tags.delall('USLT')
            m.tags.add(USLT(encoding=3, lang='chi', desc='', text=lyric))
            m.save()
            return
        if ext == '.aac':
            tags = _open_raw_id3(path, create=True)
            tags.delall('USLT')
            tags.add(USLT(encoding=3, lang='chi', desc='', text=lyric))
            tags.save(path)
            return
        if ext == '.flac':
            m = _open_flac(path)
            m['lyrics'] = [lyric]
            m.save()
            return
        if ext in MP4_EXTS:
            m = _open_mp4(path)
            m['\xa9lyr'] = [lyric]
            m.save()
            return
        if ext in OGG_EXTS:
            m = _open_ogg(path)
            m['lyrics'] = [lyric]
            m.save()
            return
        if ext in ASF_EXTS:
            from mutagen.asf import ASFValue
            m = _open_asf(path)
            m.tags['WM/Lyrics'] = [ASFValue(lyric, 0)]
            m.save()
            return
        if ext in APE_EXTS:
            tag, is_new = _open_ape(path)
            tag['Lyrics'] = lyric
            if is_new:
                tag.save(path)
            else:
                tag.save()
            return
    except TagError:
        raise
    except Exception as e:
        raise TagError(str(e)) from e
    raise TagError(f'该格式不支持内嵌歌词：{ext or path}')


# ================= 无损探测（给列表打标） =================
def scan_flags(path):
    """快速判断 (是否有内嵌歌词或同名 .lrc, 是否有封面)。MP3 走文件头 256KB 快路径。"""
    base = os.path.splitext(path)[0]
    try:
        has_lrc = os.path.exists(base + '.lrc')
    except OSError:
        has_lrc = False
    ext = ext_of(path)
    if ext == '.mp3':
        has_uslt, has_cover = False, False
        try:
            with open(path, 'rb') as f:
                # 截断的 ID3 头没有完整的长度字段，仍然保留外置歌词的检测结果。
                head = f.read(10)
                if len(head) == 10 and head.startswith(b'ID3'):
                    tag_size = ((head[6] & 0x7f) << 21) | ((head[7] & 0x7f) << 14) | \
                               ((head[8] & 0x7f) << 7) | (head[9] & 0x7f)
                    region = f.read(min(tag_size, 256 * 1024))
                    has_cover = b'APIC' in region
                    has_uslt = b'USLT' in region
        except OSError:
            pass
        return (has_lrc or has_uslt, has_cover)
    # 其它格式：用 mutagen 只读物性（不读音频数据）
    has_cover, has_embedded = False, False
    try:
        if ext == '.flac':
            m = _open_flac(path)
            has_cover = bool(m.pictures)
            has_embedded = bool(m.get('lyrics') or m.get('unsyncedlyrics'))
        elif ext in MP4_EXTS:
            m = _open_mp4(path)
            has_cover = bool(m.get('covr'))
            has_embedded = bool(m.get('\xa9lyr'))
        elif ext in OGG_EXTS:
            m = _open_ogg(path)
            has_embedded = bool(m.get('lyrics') or m.get('unsyncedlyrics'))
        elif ext in ASF_EXTS:
            m = _open_asf(path)
            has_embedded = bool(m.tags and m.tags.get('WM/Lyrics'))
        elif ext in APE_EXTS:
            tag, _is_new = _open_ape(path)
            has_cover = 'Cover Art (Front)' in tag
            has_embedded = 'Lyrics' in tag
        elif ext in ('.wav', '.aiff', '.aif', '.aac'):
            if ext == '.aac':
                tags = _open_raw_id3(path, create=False)
            elif ext == '.wav':
                tags = _open_wave(path).tags
            else:
                tags = _open_aiff(path).tags
            if tags is not None:
                has_cover = bool(tags.getall('APIC'))
                has_embedded = bool(tags.getall('USLT'))
    except Exception:
        pass
    return (has_lrc or has_embedded, has_cover)

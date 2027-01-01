"""音频/视频转换引擎：全部基于本机 ffmpeg 命令行，离线运行。

功能：
  - 音频格式转换：MP3 / WAV / FLAC / M4A / AAC / OGG / Opus（码率、采样率、声道可调）
  - 静音切除：按阈值 / 最短静音 / 保留边距 / 可选保留首尾
  - 音频裁剪：按秒或按百分比
  - 音频变速：0.25x~4x，可保持原音高
  - 音量调整：增益 dB / 峰值归一化 -1 dBFS / 淡入淡出 / 软限幅
  - 视频转 AMV：标准 160x112 @ 10fps（适配 MP3 播放器的 AMV 规格）
"""
import os
import re
import shutil
import subprocess
import sys
import uuid

CREATE_NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)

AUDIO_FORMATS = {
    'mp3': {'label': 'MP3', 'ext': '.mp3', 'desc': '日常播放与分享 · 兼容性最好', 'lossy': True},
    'wav': {'label': 'WAV', 'ext': '.wav', 'desc': '无损 PCM · 适合继续编辑', 'lossy': False},
    'flac': {'label': 'FLAC', 'ext': '.flac', 'desc': '无损压缩 · 保真收藏', 'lossy': False},
    'm4a': {'label': 'M4A', 'ext': '.m4a', 'desc': 'AAC 封装 · 苹果/手机常用', 'lossy': True},
    'aac': {'label': 'AAC', 'ext': '.aac', 'desc': 'AAC 裸流 · 软件要求 AAC 时', 'lossy': True},
    'ogg': {'label': 'OGG', 'ext': '.ogg', 'desc': 'Vorbis 编码 · 开源格式', 'lossy': True},
    'opus': {'label': 'Opus', 'ext': '.opus', 'desc': '高压缩率 · 现代编码', 'lossy': True},
}
BITRATE_CHOICES = ['64k', '96k', '128k', '192k', '256k', '320k']
SAMPLE_RATE_CHOICES = {'keep': '保持输入采样率', '44100': '44.1 kHz', '48000': '48 kHz'}
CHANNEL_CHOICES = {'keep': '保持原声道', '1': '单声道', '2': '双声道'}

VIDEO_EXTS = {'.mp4', '.mkv', '.avi', '.mov', '.webm', '.flv', '.wmv', '.m4v', '.amv',
              '.mpg', '.mpeg', '.ts', '.mts', '.m2ts', '.3gp', '.rm', '.rmvb', '.vob', '.asf', '.ogv'}
AUDIO_EXTS = {'.mp3', '.wav', '.flac', '.m4a', '.aac', '.ogg', '.opus', '.wma', '.ape', '.aiff', '.aif', '.ac3', '.mka'}

# AMV 标准规格（已在目标 MP3 播放器上实测可播：160x112 @ 10fps，ADPCM 22050Hz 单声道）
AMV_SPEC = {'width': 160, 'height': 112, 'fps': 10, 'sample_rate': 22050}


class ConversionError(Exception):
    pass


def app_base_dir():
    return os.path.dirname(sys.executable) if getattr(sys, 'frozen', False) else os.path.dirname(os.path.abspath(__file__))


_ffmpeg_cache = None


def find_ffmpeg():
    """按优先级定位 ffmpeg.exe：环境变量 → 软件目录 → 项目/工具目录 → PATH。"""
    global _ffmpeg_cache
    if _ffmpeg_cache and os.path.isfile(_ffmpeg_cache):
        return _ffmpeg_cache
    base = app_base_dir()
    here = os.path.dirname(os.path.abspath(__file__))
    candidates = [
        os.environ.get('MUSIC_MANAGER_FFMPEG', ''),
        os.path.join(base, 'ffmpeg.exe'),
        os.path.join(base, 'tools', 'ffmpeg.exe'),
        os.path.join(base, 'bin', 'ffmpeg.exe'),
        os.path.join(here, 'ffmpeg.exe'),
        os.path.join(here, 'tools', 'ffmpeg.exe'),
        r'H:\App\MP3 MANAGER\ffmpeg.exe',
        r'H:\WorkBuddy\ffmpeg\ffmpeg.exe',
        shutil.which('ffmpeg') or '',
    ]
    for c in candidates:
        if c and os.path.isfile(c):
            _ffmpeg_cache = c
            return c
    raise ConversionError('未找到 ffmpeg.exe：请把它放在软件目录（与 MusicManager.exe 同级）或设置环境变量 MUSIC_MANAGER_FFMPEG')


def run_ffmpeg(args, timeout=1800, binary=False):
    ff = find_ffmpeg()
    cmd = [ff] + list(args)
    try:
        if binary:
            return subprocess.run(cmd, capture_output=True, text=False, timeout=timeout,
                                  creationflags=CREATE_NO_WINDOW)
        return subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8', errors='replace',
                              timeout=timeout, creationflags=CREATE_NO_WINDOW)
    except subprocess.TimeoutExpired:
        raise ConversionError('处理超时（文件可能过大或已损坏）')
    except OSError as ex:
        raise ConversionError(f'无法启动 ffmpeg：{ex}')


def _last_error(stderr):
    lines = [ln.strip() for ln in (stderr or '').splitlines() if ln.strip()]
    if not lines:
        return '未知错误'
    return lines[-1][:300]


def probe_media(path):
    """读取时长、音视频轨、音频采样率；解析失败时对应字段为 None/False。"""
    info = {'duration': None, 'has_audio': False, 'has_video': False, 'sample_rate': None, 'channels': None}
    r = run_ffmpeg(['-hide_banner', '-i', path], timeout=30)
    text = r.stderr or ''
    m = re.search(r'Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)', text)
    if m:
        info['duration'] = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    for line in text.splitlines():
        if 'Stream #' in line and 'Audio:' in line:
            info['has_audio'] = True
            ms = re.search(r'(\d+)\s*Hz', line)
            if ms:
                info['sample_rate'] = int(ms.group(1))
            mc = re.search(r'Hz,\s*([^,]+)', line)
            if mc:
                layout = mc.group(1).strip().lower()
                if 'mono' in layout:
                    info['channels'] = 1
                elif 'stereo' in layout or '2 channels' in layout or '2.0' in layout:
                    info['channels'] = 2
        if 'Stream #' in line and 'Video:' in line:
            info['has_video'] = True
    return info


def sanitize_stem(name, max_len=60):
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', name).strip().rstrip('. ')
    stem = stem[:max_len].rstrip('. ')
    return stem or 'output'


def unique_output_path(out_dir, stem, ext, source=None):
    stem = sanitize_stem(stem)
    base = stem
    src_abs = os.path.normcase(os.path.abspath(source)) if source else None
    i = 1
    while True:
        candidate = os.path.join(out_dir, f'{base}{ext}')
        exists = os.path.exists(candidate)
        same_as_src = src_abs is not None and os.path.normcase(os.path.abspath(candidate)) == src_abs
        if not exists and not same_as_src:
            return candidate
        i += 1
        if i > 999:
            suffix = uuid.uuid4().hex[:6]
            return os.path.join(out_dir, f'{base}_{suffix}{ext}')
        base = f'{stem} ({i})'


def _codec_args(fmt, bitrate='192k'):
    bitrate = bitrate if bitrate in BITRATE_CHOICES else '192k'
    meta = AUDIO_FORMATS[fmt]
    if fmt == 'mp3':
        return ['-c:a', 'libmp3lame', '-b:a', bitrate, '-id3v2_version', '3']
    if fmt == 'wav':
        return ['-c:a', 'pcm_s16le']
    if fmt == 'flac':
        return ['-c:a', 'flac', '-compression_level', '5']
    if fmt == 'm4a':
        return ['-c:a', 'aac', '-b:a', bitrate, '-movflags', '+faststart']
    if fmt == 'aac':
        return ['-c:a', 'aac', '-b:a', bitrate]
    if fmt == 'ogg':
        return ['-c:a', 'libvorbis', '-b:a', bitrate]
    if fmt == 'opus':
        return ['-c:a', 'libopus', '-b:a', bitrate]
    raise ConversionError(f'不支持的音频格式：{meta.get("label", fmt)}')


def _audio_output_args(fmt, bitrate, sample_rate, channels):
    args = list(_codec_args(fmt, bitrate))
    if sample_rate not in (None, '', 'keep'):
        sr = str(sample_rate)
        if fmt == 'opus' and sr not in ('48000', '24000', '16000', '12000', '8000'):
            sr = '48000'  # libopus 不支持 44.1kHz，自动落到 48kHz
        args += ['-ar', sr]
    if channels not in (None, '', 'keep'):
        args += ['-ac', str(channels)]
    return args


def _encode_audio(src, fmt, out_dir, bitrate='192k', sample_rate='keep', channels='keep',
                  audio_filter=None, stem_suffix='', input_args=None, timeout=1800, probe=None):
    if fmt not in AUDIO_FORMATS:
        raise ConversionError(f'不支持的输出格式：{fmt}')
    if not os.path.isfile(src):
        raise ConversionError('源文件不存在')
    info = probe or probe_media(src)
    if not info['has_audio']:
        raise ConversionError('源文件中没有音频轨道')
    os.makedirs(out_dir, exist_ok=True)
    out = unique_output_path(out_dir, os.path.splitext(os.path.basename(src))[0] + stem_suffix,
                             AUDIO_FORMATS[fmt]['ext'], source=src)
    args = ['-hide_banner', '-loglevel', 'error', '-y']
    if input_args:
        args += input_args
    args += ['-i', src, '-map', '0:a:0', '-vn', '-sn', '-dn', '-map_metadata', '0']
    if audio_filter:
        args += ['-af', audio_filter]
    args += _audio_output_args(fmt, bitrate, sample_rate, channels)
    args += [out]
    r = run_ffmpeg(args, timeout=timeout)
    if r.returncode != 0 or not os.path.isfile(out) or os.path.getsize(out) <= 0:
        if os.path.isfile(out):
            try:
                os.remove(out)
            except OSError:
                pass
        raise ConversionError(_last_error(r.stderr))
    return out


# ================= 各功能实现 =================
def convert_audio(src, fmt, out_dir, bitrate='192k', sample_rate='keep', channels='keep'):
    """音频/视频 → 音频格式；fmt 可为音频格式或 'amv'（视频输入）。"""
    if fmt == 'amv':
        return convert_to_amv(src, out_dir)
    return _encode_audio(src, fmt, out_dir, bitrate=bitrate, sample_rate=sample_rate, channels=channels)


def _atempo_chain(speed):
    parts = []
    s = float(speed)
    while s > 2.0:
        parts.append('atempo=2.0')
        s /= 2.0
    while s < 0.5:
        parts.append('atempo=0.5')
        s /= 0.5
    parts.append(f'atempo={s:.6f}')
    return parts


def build_silence_filter(threshold_db=-40, min_silence=0.5, margin=0.1, keep_edges=False):
    thr = f'{min(-1, int(round(float(threshold_db))))}dB'
    min_s = max(0.05, float(min_silence))
    margin = max(0.0, float(margin))
    parts = []
    if not keep_edges:
        parts.append(f'silenceremove=start_periods=1:start_duration=0:start_threshold={thr}:start_silence=0')
        parts.append('areverse')
        parts.append(f'silenceremove=start_periods=1:start_duration=0:start_threshold={thr}:start_silence=0')
        parts.append('areverse')
    parts.append(f'silenceremove=stop_periods=-1:stop_duration={min_s}:stop_threshold={thr}:stop_silence={margin}')
    return ','.join(parts)


def remove_silence(src, fmt, out_dir, bitrate='192k', sample_rate='keep', channels='keep',
                   threshold_db=-40, min_silence=0.5, margin=0.1, keep_edges=False):
    af = build_silence_filter(threshold_db, min_silence, margin, keep_edges)
    out = _encode_audio(src, fmt, out_dir, bitrate=bitrate, sample_rate=sample_rate, channels=channels,
                        audio_filter=af, stem_suffix='_去静音')
    info = probe_media(out)
    if not info['duration'] or info['duration'] < 0.05:
        try:
            os.remove(out)
        except OSError:
            pass
        raise ConversionError('处理结果为空（可能整段都被判定为静音）')
    return out


def crop_audio(src, fmt, out_dir, bitrate='192k', sample_rate='keep', channels='keep',
               mode='seconds', start=0.0, end=0.0):
    if not os.path.isfile(src):
        raise ConversionError('源文件不存在')
    info = probe_media(src)
    if not info['has_audio']:
        raise ConversionError('源文件中没有音频轨道')
    dur = info['duration']
    start, end = float(start or 0), float(end or 0)
    if mode == 'percent':
        if not dur:
            raise ConversionError('无法读取音频时长，不能按百分比裁剪')
        if not (0 <= start < 100):
            raise ConversionError('开始百分比需在 0~99 之间')
        end_pct = 100.0 if end <= 0 else end
        if not (start < end_pct <= 100):
            raise ConversionError('结束百分比必须大于开始百分比，且不超过 100')
        s_sec, e_sec = dur * start / 100.0, dur * end_pct / 100.0
    else:
        if start < 0:
            raise ConversionError('开始时间不能为负数')
        if end <= 0:
            e_sec = dur or 0
        else:
            e_sec = end
        if dur:
            e_sec = min(e_sec, dur)
            start = min(start, dur)
        if e_sec - start < 0.05:
            raise ConversionError('结束时间必须大于开始时间')
        s_sec = start
    s_sec = max(0.0, s_sec)
    duration = max(0.05, e_sec - s_sec)
    in_args = []
    if s_sec > 0:
        in_args += ['-ss', f'{s_sec:.3f}']
    in_args += ['-t', f'{duration:.3f}']
    return _encode_audio(src, fmt, out_dir, bitrate=bitrate, sample_rate=sample_rate, channels=channels,
                         stem_suffix='_裁剪', input_args=in_args, probe=info)


def change_speed(src, fmt, out_dir, bitrate='192k', sample_rate='keep', channels='keep',
                 speed=1.0, keep_pitch=True):
    try:
        speed = float(speed)
    except (TypeError, ValueError):
        raise ConversionError('倍速必须是数字')
    if not (0.25 <= speed <= 4.0):
        raise ConversionError('倍速需在 0.25× ~ 4× 之间')
    if abs(speed - 1.0) < 1e-6:
        return _encode_audio(src, fmt, out_dir, bitrate=bitrate, sample_rate=sample_rate,
                             channels=channels, stem_suffix='_1x')
    info = probe_media(src)
    if keep_pitch:
        af = ','.join(_atempo_chain(speed))
    else:
        sr = int(info.get('sample_rate') or 44100)
        af = f'asetrate={int(round(sr * speed))},aresample={sr}'
    tag = f'_{speed:g}x'
    return _encode_audio(src, fmt, out_dir, bitrate=bitrate, sample_rate=sample_rate, channels=channels,
                         audio_filter=af, stem_suffix=tag, probe=info)


def probe_max_volume(src):
    r = run_ffmpeg(['-hide_banner', '-nostats', '-i', src, '-map', '0:a:0', '-vn', '-sn', '-dn',
                    '-af', 'volumedetect', '-f', 'null', '-'], timeout=900)
    text = r.stderr or ''
    m = re.search(r'max_volume:\s*(-?[\d.]+)\s*dB', text)
    if not m:
        return None
    try:
        return float(m.group(1))
    except ValueError:
        return None


def adjust_volume(src, fmt, out_dir, bitrate='192k', sample_rate='keep', channels='keep',
                  gain_db=0.0, normalize=False, fade_in=0.0, fade_out=0.0, limiter=False):
    if not os.path.isfile(src):
        raise ConversionError('源文件不存在')
    info = probe_media(src)
    if not info['has_audio']:
        raise ConversionError('源文件中没有音频轨道')
    dur = info['duration'] or 0.0
    try:
        gain_db = float(gain_db or 0)
        fade_in = max(0.0, float(fade_in or 0))
        fade_out = max(0.0, float(fade_out or 0))
    except (TypeError, ValueError):
        raise ConversionError('增益/淡入淡出必须是数字')
    if not (-60 <= gain_db <= 60):
        raise ConversionError('增益建议在 -60 ~ +60 dB 之间')
    parts = []
    if normalize:
        max_vol = probe_max_volume(src)
        if max_vol is not None:
            parts.append(f'volume={(-1.0 - max_vol):+.2f}dB')
        elif abs(gain_db) > 0.01:
            parts.append(f'volume={gain_db:+.2f}dB')
    elif abs(gain_db) > 0.01:
        parts.append(f'volume={gain_db:+.2f}dB')
    if limiter:
        parts.append('alimiter=limit=0.891:level=false')
    if fade_in > 0:
        if dur and fade_in > dur:
            fade_in = dur
        parts.append(f'afade=t=in:st=0:d={fade_in:.3f}')
    if fade_out > 0:
        if dur:
            d = min(fade_out, dur)
            st = max(0.0, dur - d)
            parts.append(f'afade=t=out:st={st:.3f}:d={d:.3f}')
    af = ','.join(parts) if parts else None
    return _encode_audio(src, fmt, out_dir, bitrate=bitrate, sample_rate=sample_rate, channels=channels,
                         audio_filter=af, stem_suffix='_音量', probe=info)


def convert_to_amv(src, out_dir):
    """视频 → AMV 标准格式（160x112 @10fps，AMV 视频 + ADPCM 22050Hz 单声道）。"""
    if not os.path.isfile(src):
        raise ConversionError('源文件不存在')
    info = probe_media(src)
    if not info['has_video']:
        raise ConversionError('没有视频画面，无法转为 AMV（纯音频请选择音频格式）')
    os.makedirs(out_dir, exist_ok=True)
    out = unique_output_path(out_dir, os.path.splitext(os.path.basename(src))[0], '.amv', source=src)
    w, h, fps, sr = AMV_SPEC['width'], AMV_SPEC['height'], AMV_SPEC['fps'], AMV_SPEC['sample_rate']
    args = ['-hide_banner', '-loglevel', 'error', '-y', '-i', src]
    if not info['has_audio']:
        args += ['-f', 'lavfi', '-i', f'anullsrc=r={sr}:cl=mono']
    args += ['-map', '0:v:0', '-map', '1:a:0' if not info['has_audio'] else '0:a:0',
             '-vf', f'scale={w}:{h}:force_original_aspect_ratio=decrease,'
                    f'pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=black,fps={fps}',
             '-r', str(fps), '-c:v', 'amv', '-q:v', '5',
             '-c:a', 'adpcm_ima_amv', '-block_size', '2205', '-ac', '1', '-ar', str(sr),
             '-shortest', '-f', 'amv', out]
    r = run_ffmpeg(args, timeout=3600)
    if r.returncode != 0 or not os.path.isfile(out) or os.path.getsize(out) <= 0:
        if os.path.isfile(out):
            try:
                os.remove(out)
            except OSError:
                pass
        raise ConversionError(_last_error(r.stderr))
    return out


# ================= 波形可视化支持 =================
def get_waveform_peaks(src, buckets=1200):
    """把音频（含视频音轨）解码为 8kHz 单声道 PCM，按桶计算 min/max 峰值。

    返回 {'peaks': [[lo, hi], ...], 'duration': 秒, 'sample_rate': 原采样率}；
    lo/hi 为 -100~100 的百分比，供前端 Canvas 绘制波形。
    """
    if not os.path.isfile(src):
        raise ConversionError('源文件不存在')
    info = probe_media(src)
    if not info['has_audio']:
        raise ConversionError('文件中没有音频轨道')
    dur = info.get('duration') or 0.0
    if dur <= 0:
        raise ConversionError('无法读取音频时长')
    r = run_ffmpeg(['-hide_banner', '-loglevel', 'error', '-i', src, '-map', '0:a:0', '-vn',
                    '-ac', '1', '-ar', '8000', '-f', 's16le', '-'], timeout=900, binary=True)
    raw = r.stdout or b''
    if len(raw) < 2:
        raise ConversionError('无法解码波形数据')
    from array import array
    samples = array('h')
    samples.frombytes(raw[:len(raw) - len(raw) % 2])
    n = len(samples)
    if not n:
        raise ConversionError('无法解码波形数据')
    buckets = max(60, min(int(buckets), 2400))
    step = n / float(buckets)
    peaks = []
    for i in range(buckets):
        a = int(i * step)
        b = max(a + 1, min(n, int((i + 1) * step)))
        chunk = samples[a:b]
        lo = min(chunk) / 32768.0 * 100.0
        hi = max(chunk) / 32768.0 * 100.0
        peaks.append([round(lo, 1), round(hi, 1)])
    return {'peaks': peaks, 'duration': float(dur), 'sample_rate': info.get('sample_rate')}


def detect_silence_ranges(src, threshold_db=-40.0, min_silence=0.5, margin=0.1):
    """用 silencedetect 找出静音区间 [(start, end), ...]，供可视化高亮。"""
    if not os.path.isfile(src):
        raise ConversionError('源文件不存在')
    thr = max(-60.0, min(0.0, float(threshold_db or -40)))
    d = max(0.05, float(min_silence or 0.5))
    r = run_ffmpeg(['-hide_banner', '-nostats', '-i', src, '-map', '0:a:0', '-vn',
                    '-af', f'silencedetect=noise={thr:.2f}dB:d={d:.3f}', '-f', 'null', '-'], timeout=900)
    ranges = []
    start = None
    for line in (r.stderr or '').splitlines():
        m = re.search(r'silence_start:\s*([\d.]+)', line)
        if m:
            start = float(m.group(1))
            continue
        m = re.search(r'silence_end:\s*([\d.]+)', line)
        if m and start is not None:
            end = float(m.group(1))
            try:
                mrg = max(0.0, float(margin or 0))
            except (TypeError, ValueError):
                mrg = 0.0
            s = max(0.0, start + mrg)
            e = max(s, end - mrg)
            if e - s >= 0.02:
                ranges.append([round(s, 3), round(e, 3)])
            start = None
    return ranges


def render_preview(src, out_path, audio_filter=None, start=0.0, duration=20.0, bitrate='128k'):
    """生成一段短试听 mp3（默认从头 20 秒，带当前滤镜），供浏览器直接播放。"""
    args = ['-hide_banner', '-loglevel', 'error', '-y']
    if start and start > 0:
        args += ['-ss', f'{float(start):.3f}']
    args += ['-i', src, '-map', '0:a:0', '-vn']
    if audio_filter:
        args += ['-af', audio_filter]
    if duration and duration > 0:
        args += ['-t', f'{float(duration):.3f}']
    args += ['-c:a', 'libmp3lame', '-b:a', bitrate, out_path]
    r = run_ffmpeg(args, timeout=900)
    if r.returncode != 0 or not os.path.isfile(out_path) or os.path.getsize(out_path) <= 0:
        if os.path.isfile(out_path):
            try:
                os.remove(out_path)
            except OSError:
                pass
        raise ConversionError(_last_error(r.stderr))
    return out_path


def open_folder(path):
    try:
        os.makedirs(path, exist_ok=True)
        os.startfile(path)
    except Exception:
        pass


def human_size(n):
    try:
        n = float(n)
    except (TypeError, ValueError):
        return '—'
    if n < 1024:
        return f'{int(n)} B'
    if n < 1024 * 1024:
        return f'{n / 1024:.0f} KB'
    if n < 1024 * 1024 * 1024:
        return f'{n / 1048576:.1f} MB'
    return f'{n / 1073741824:.2f} GB'


def fmt_duration(sec):
    if not sec:
        return '--:--'
    sec = int(round(float(sec)))
    return f'{sec // 60}:{sec % 60:02d}'

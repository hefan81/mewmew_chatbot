"""ffmpeg 相关的小工具：找可执行文件、探测时长、切片段。

为什么需要它：
- QQ 语音条一般**单条不超过 60 秒**，3 分钟的成品必须切片才能当语音发
- 找不到 ffmpeg 时插件不报错，而是退化成「发完整 mp3 文件」，保证功能可用

查找顺序（谁先找到用谁）：
1. 配置里手填的 ``ffmpeg_path``
2. 系统 PATH
3. 插件目录 ``bin``
4. 统一配置 ``nbot.paths.ffmpeg_search_dirs``
5. 统一配置 ``nbot.paths.rvc_backend_dirs`` 下的 RVC 整合包自带 ffmpeg
   （在配置的根目录下最多向下找 4 层，兼容版本号目录和 ``runtime`` 子目录）
"""

from __future__ import annotations

import glob
import os
import re
import shutil
import subprocess
from typing import List, Optional

from nbot.config import get_path_list

_PLUGIN_DIR = os.path.dirname(os.path.abspath(__file__))


def _extra_dirs(extra_dirs: Optional[List[str]] = None) -> List[str]:
    if extra_dirs is None:
        configured = [str(path) for path in get_path_list("ffmpeg_search_dirs")]
    else:
        configured = [str(path) for path in extra_dirs]
    dirs = [os.path.join(_PLUGIN_DIR, "bin")]
    for directory in configured:
        dirs.append(directory)
        dirs.append(os.path.join(directory, "bin"))
    return dirs


def _rvc_roots(rvc_roots: Optional[List[str]] = None) -> List[str]:
    if rvc_roots is None:
        return [str(path) for path in get_path_list("rvc_backend_dirs")]
    return [str(path) for path in rvc_roots]


def _find(
    name: str,
    explicit: str = "",
    extra_dirs: Optional[List[str]] = None,
    rvc_roots: Optional[List[str]] = None,
) -> Optional[str]:
    if explicit and os.path.isfile(explicit):
        return explicit
    hit = shutil.which(name)
    if hit:
        return hit
    for d in _extra_dirs(extra_dirs):
        for fn in (f"{name}.exe", name):
            p = os.path.join(d, fn)
            if os.path.isfile(p):
                return p
    for root in _rvc_roots(rvc_roots):
        candidates = [root, os.path.join(root, "bin")]
        for depth in range(1, 5):
            pattern = os.path.join(root, *(["*"] * depth), f"{name}.exe")
            candidates.extend(sorted(glob.glob(pattern)))
        for directory in candidates:
            for fn in (f"{name}.exe", name):
                p = os.path.join(directory, fn)
                if os.path.isfile(p):
                    return p
    return None


def find_ffmpeg(
    explicit: str = "",
    extra_dirs: Optional[List[str]] = None,
    rvc_roots: Optional[List[str]] = None,
) -> Optional[str]:
    return _find("ffmpeg", explicit, extra_dirs=extra_dirs, rvc_roots=rvc_roots)


def find_ffprobe(
    explicit: str = "",
    extra_dirs: Optional[List[str]] = None,
    rvc_roots: Optional[List[str]] = None,
) -> Optional[str]:
    return _find("ffprobe", explicit, extra_dirs=extra_dirs, rvc_roots=rvc_roots)


def _run(cmd: List[str], timeout: float = 120.0) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=timeout,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


_DUR_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")


def probe_duration(path: str, ffmpeg: Optional[str] = None, ffprobe: Optional[str] = None) -> Optional[float]:
    """返回音频时长（秒）；拿不到返回 None。

    优先 ffprobe，没有 ffprobe 就用 ``ffmpeg -i`` 的 stderr 里那行 Duration。
    """
    if not os.path.isfile(path):
        return None
    if ffprobe:
        try:
            p = _run([
                ffprobe, "-v", "error", "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1", path,
            ], timeout=30)
            txt = p.stdout.decode("utf-8", "ignore").strip()
            if txt:
                return float(txt)
        except Exception:
            pass
    if ffmpeg:
        try:
            p = _run([ffmpeg, "-hide_banner", "-i", path], timeout=30)
            m = _DUR_RE.search(p.stdout.decode("utf-8", "ignore"))
            if m:
                h, mm, ss = m.groups()
                return int(h) * 3600 + int(mm) * 60 + float(ss)
        except Exception:
            pass
    return None


def is_playable(
    path: str,
    ffmpeg: Optional[str] = None,
    seconds: float = 1.5,
    min_pcm_bytes: int = 8000,
) -> tuple:
    """试着真解一小段，判断这个文件到底是不是能放的音频。

    为什么要这么狠：jkapi 的**酷我源**会给出加密音频（头几个字节是乱码，
    扩展名和 Content-Type 都还是 mp3）。ffprobe 都能「认」成 mp3，
    只有真解码才会报 ``Header missing`` / ``Invalid data found``，
    然后后端那边就变成一句看不懂的 ``ffmpeg returned error code: 1``。

    返回 ``(ok, detail)``：ok 为 True 表示能解出至少 ``min_pcm_bytes`` 字节 PCM。
    """
    if not path or not os.path.isfile(path) or os.path.getsize(path) < 4096:
        return False, "文件不存在或太小"
    if not ffmpeg:
        return True, "没有 ffmpeg，跳过校验"
    try:
        # 注意不能用 _run()：它把 stderr 并进 stdout，报错文本会被当成 PCM 算长度。
        p = subprocess.run(
            [ffmpeg, "-hide_banner", "-v", "error", "-nostdin", "-i", path,
             "-t", str(seconds), "-ac", "1", "-ar", "8000", "-f", "s16le", "-"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=60,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        got = len(p.stdout or b"")
        err = (p.stderr or b"").decode("utf-8", "ignore").strip().splitlines()
        tail = " / ".join(err[-2:]) if err else ""
        if p.returncode != 0:
            if "Header missing" in tail or "Invalid data" in tail:
                return False, "音源是加密的（放不出来）"
            return False, f"解码失败（{tail[:80] or 'rc=%d' % p.returncode}）"
        if got >= min_pcm_bytes:
            return True, f"解出 {got} 字节 PCM"
        return False, f"解不出声音（只有 {got} 字节）"
    except Exception as exc:  # noqa: BLE001
        return False, f"校验出错: {exc}"


def slice_mp3(
    src: str,
    dst: str,
    ffmpeg: str,
    start: float = 0.0,
    duration: Optional[float] = None,
    bitrate: str = "128k",
) -> bool:
    """把 ``src`` 的一段切成 mp3，成功返回 True。"""
    os.makedirs(os.path.dirname(dst) or ".", exist_ok=True)
    cmd = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error"]
    if start > 0:
        cmd += ["-ss", f"{start:.3f}"]
    cmd += ["-i", src]
    if duration is not None:
        cmd += ["-t", f"{duration:.3f}"]
    cmd += ["-acodec", "libmp3lame", "-b:a", bitrate, "-ar", "44100", dst]
    try:
        _run(cmd, timeout=180)
        return os.path.isfile(dst) and os.path.getsize(dst) > 1024
    except Exception:
        return False


def split_for_voice(
    src: str,
    out_dir: str,
    ffmpeg: str,
    segment_secs: float = 60.0,
    limit: int = 3,
) -> List[str]:
    """按 QQ 语音上限切片，最多切 ``limit`` 段（避免一次刷屏）。"""
    total = probe_duration(src, ffmpeg=ffmpeg) or 0.0
    os.makedirs(out_dir, exist_ok=True)
    base = os.path.splitext(os.path.basename(src))[0]
    parts: List[str] = []
    if total <= 0:
        return parts
    idx = 1
    start = 0.0
    while start < total and idx <= limit:
        dur = min(segment_secs, total - start)
        if dur < 1.0:
            break
        dst = os.path.join(out_dir, f"{base}_part{idx}.mp3")
        if slice_mp3(src, dst, ffmpeg, start=start, duration=dur):
            parts.append(dst)
        start += segment_secs
        idx += 1
    return parts


def fmt_duration(secs: Optional[float]) -> str:
    if not secs:
        return "未知时长"
    m, s = divmod(int(round(secs)), 60)
    return f"{m}分{s:02d}秒" if m else f"{s}秒"


# ---------------------------------------------------------------- 高潮切片
# 语音条从歌曲开头切会变成一整段前奏，听感很差。这里用「音量能量」找高潮：
# 解码成 8kHz 单声道 PCM，按秒算 RMS，再滑窗找平均能量最高的 segment_secs 段。
# 高潮的特征是「持续地响」，所以打分用「平均能量 70% + 低分位能量 30%」，
# 避免选到只有一秒爆音的段落。真正做混音/识别的精度用不着，8kHz 足够。


def _pcm_mono(src: str, ffmpeg: str, sample_rate: int = 8000, timeout: float = 300.0) -> bytes:
    """把音频解码成 16bit 单声道裸 PCM（走 stdout 管道，不落临时文件）。"""
    cmd = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-i", src,
        "-vn", "-ac", "1", "-ar", str(sample_rate), "-f", "s16le", "-",
    ]
    try:
        p = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception:
        return b""
    return p.stdout or b""


def _energy_track(pcm: bytes, sample_rate: int) -> List[float]:
    """每秒一个 RMS 值（带 3 秒平滑）。"""
    body = pcm[: len(pcm) // 2 * 2]
    try:
        import numpy as np

        data = np.frombuffer(body, dtype=np.int16).astype(np.float32)
        n = len(data) // sample_rate
        if n <= 0:
            return []
        blocks = data[: n * sample_rate].reshape(n, sample_rate)
        rms = np.sqrt((blocks ** 2).mean(axis=1))
        if n >= 3:
            rms = np.convolve(rms, np.ones(3) / 3.0, mode="same")
        return [float(x) for x in rms]
    except Exception:
        import array
        import math

        arr = array.array("h")
        arr.frombytes(body)
        n = len(arr) // sample_rate
        out: List[float] = []
        for i in range(n):
            chunk = arr[i * sample_rate:(i + 1) * sample_rate]
            if not chunk:
                continue
            acc = 0.0
            for v in chunk:
                acc += float(v) * float(v)
            out.append(math.sqrt(acc / len(chunk)))
        return out


def _mid_start(total: float, segment_secs: float) -> float:
    return max(0.0, (total - segment_secs) / 2.0)


def pick_chorus_start(src: str, ffmpeg: str, segment_secs: float = 45.0) -> float:
    """估一个「听起来像高潮」的起点（秒）。拿不准就退到中间，绝不返回负数。"""
    if not os.path.isfile(src) or not ffmpeg:
        return 0.0
    total = probe_duration(src, ffmpeg=ffmpeg) or 0.0
    if total <= segment_secs + 8:
        return 0.0
    sr = 8000
    pcm = _pcm_mono(src, ffmpeg, sr)
    if len(pcm) < sr * 4:
        return _mid_start(total, segment_secs)
    track = _energy_track(pcm, sr)
    n = len(track)
    seg = int(max(1, min(segment_secs, n)))
    if n < seg + 2:
        return _mid_start(total, segment_secs)

    lo = int(total * 0.10)
    hi = int(min(n - seg, total * 0.94 - segment_secs))
    hi = max(lo, hi)
    scored = []
    for s in range(lo, hi + 1):
        window = track[s: s + seg]
        if len(window) < seg * 0.6:
            break
        avg = sum(window) / len(window)
        low = sorted(window)[max(0, len(window) // 5)]
        scored.append((s, avg * 0.7 + low * 0.3))
    if not scored:
        return _mid_start(total, segment_secs)
    best_v = max(v for _, v in scored)
    # 第一个副歌通常就是最抓耳的那段，所以在「够响」的窗口里挑最早的，
    # 而不是死挑全场最响的（那往往是最后的升 key 副歌）
    threshold = best_v * 0.95
    for s, v in scored:
        if v >= threshold:
            return float(s)
    return float(scored[0][0])


def chorus_preview(
    src: str,
    out_dir: str,
    ffmpeg: str,
    segment_secs: float = 45.0,
    limit: int = 1,
) -> List[str]:
    """从高潮处切 ``limit`` 段语音条（每段 ≤ ``segment_secs``）。"""
    if not os.path.isfile(src):
        return []
    os.makedirs(out_dir, exist_ok=True)
    total = probe_duration(src, ffmpeg=ffmpeg) or 0.0
    start = pick_chorus_start(src, ffmpeg, segment_secs)
    if total > 0 and start + 1.0 >= total:
        start = 0.0
    base = os.path.splitext(os.path.basename(src))[0]
    parts: List[str] = []
    idx = 1
    cursor = start
    while idx <= max(1, limit):
        if total > 0:
            dur = min(segment_secs, total - cursor)
        else:
            dur = segment_secs
        if dur is not None and dur < 1.0:
            break
        dst = os.path.join(out_dir, f"{base}_part{idx}.mp3")
        if slice_mp3(src, dst, ffmpeg, start=cursor, duration=dur):
            parts.append(dst)
        cursor += segment_secs
        idx += 1
    return parts

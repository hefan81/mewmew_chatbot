"""音乐搜索 / 音源解析。

三层来源，按可靠性排序：

1. **直链**：用户直接发来音频 URL（mp3/wav/flac/m4a）→ 原样交给后端
2. **jkapi.com**：按歌名搜索，返回 mp3 直链（QQ 音乐）
3. **B 站搜索**：返回 BV 号，给只认「网易云 id / B 站 BV」的老版后端兜底

实测要点（2026-11-19 验证）：
- jkapi 的 ``plat=qq`` 才能稳定命中原唱；``plat=wy`` 大量返回翻唱/beat
  （搜「晴天_周杰伦」时 wy 给出 ``name=落叶小礼物 artist=晴天``）
- jkapi **不支持 HEAD**，只能 GET；直链有效期约数小时，拿到就该立刻用
- jkapi 的 ``name`` 参数用下划线分词（空格会搜不到）
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any, Dict, List, Optional, Sequence

import requests

LOG = logging.getLogger("rvc_cover.music_api")

JKAPI_URL = "https://jkapi.com/api/music"
BILI_SEARCH_URL = "https://api.bilibili.com/x/web-interface/search/type"
BILI_WBI_SEARCH_URL = "https://api.bilibili.com/x/web-interface/wbi/search/type"

# jkapi 可用的平台，按命中质量排序（实测：qq 最准，其次酷狗/酷我，wy 偶尔给翻唱）
JKAPI_PLATFORMS = ("qq", "kg", "kw", "wy")

_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)

AUDIO_EXTS = (".mp3", ".wav", ".flac", ".m4a", ".aac", ".ogg", ".opus")

# 搜索前要去掉的噪音词，避免「翻唱一首晴天」整串喂给接口
_NOISE_PREFIXES = (
    "帮我", "给我", "麻烦", "请", "能不能", "可以", "我想听", "我要听", "想听",
    "翻唱一下", "翻唱一首", "翻唱", "清唱一下", "清唱一首", "清唱", "cover", "唱一首", "唱个",
)
_NOISE_SUFFIXES = ("吧", "呗", "好吗", "可以吗", "谢谢", "喵", "喵~", "~", "～", "!", "！", "。", "?")


def looks_like_audio_url(text: str) -> bool:
    """是不是一条可以直接喂给后端的音频直链。"""
    t = (text or "").strip().lower()
    if not t.startswith(("http://", "https://")):
        return False
    # 允许带 query（网易云直链后面挂着很长的鉴权串）
    base = t.split("?", 1)[0]
    return base.endswith(AUDIO_EXTS)


def looks_like_url(text: str) -> bool:
    return (text or "").strip().lower().startswith(("http://", "https://"))


def clean_keyword(text: str) -> str:
    """把「帮我翻唱一首《晴天》吧喵~」压成「晴天」。"""
    kw = (text or "").strip()
    if not kw:
        return ""
    # 去掉书名号/引号，但保留里面的内容
    kw = re.sub(r"[《》「」『』“”\"'‘’]", "", kw)
    changed = True
    while changed:
        changed = False
        for p in _NOISE_PREFIXES:
            if kw.lower().startswith(p.lower()) and len(kw) > len(p):
                kw = kw[len(p):].strip()
                changed = True
        for s in _NOISE_SUFFIXES:
            if kw.endswith(s) and len(kw) > len(s):
                kw = kw[: -len(s)].strip()
                changed = True
    # 「一首」「首」这类量词
    kw = re.sub(r"^(一首|首|个|下)", "", kw).strip()
    return kw


def _split_name_artist(keyword: str) -> tuple[str, str]:
    """把「晴天 周杰伦」「晴天-周杰伦」「晴天 原唱:周杰伦」拆成 (歌名, 歌手)。"""
    kw = keyword.strip()
    kw = re.sub(r"[（(]\s*原唱[：:]\s*([^)）]+)[)）]", r" \1", kw)
    for sep in (" - ", "-", "–", "—", "—", "／", "/", "|"):
        if sep in kw:
            a, b = kw.split(sep, 1)
            if a.strip() and b.strip():
                return a.strip(), b.strip()
    parts = kw.split()
    if len(parts) >= 2:
        # 中文歌名常常不含空格，所以「第一个词是歌名、后面是歌手」只在有多个词时成立
        return parts[0], " ".join(parts[1:])
    return kw, ""


def _norm(text: str) -> str:
    """归一化：去空格/大小写/标点，只留中日韩与字母数字，方便比相似度。"""
    t = (text or "").lower()
    return re.sub(r"[^\w\u4e00-\u9fff]+", "", t)


_BRACKET_RE = re.compile(r"[（(\[【].*?[)）\]】]")


def _clean_song_name(title: str) -> str:
    """去掉括号注释（「起风了 (旧版)」→「起风了」），避免被后缀拉低相似度。"""
    t = _BRACKET_RE.sub(" ", title or "")
    return re.sub(r"\s+", " ", t).strip()


def _name_similarity(want_name: str, result_name: str) -> float:
    a, b = _norm(want_name), _norm(_clean_song_name(result_name))
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if a in b or b in a:
        short, long_ = (a, b) if len(a) <= len(b) else (b, a)
        # 短串得占长串相当比例才算包含，否则「xyz」会被当成「不存在的歌名xyzabc」的命中
        if len(short) >= max(2, int(len(long_) * 0.6)):
            return 0.9
        return 0.3
    from difflib import SequenceMatcher

    return SequenceMatcher(None, a, b).ratio()


def _score(result: Dict[str, Any], want_name: str, want_artist: str) -> int:
    """给 jkapi 的结果打分，用来在多轮试探里挑最像原唱的那条。"""
    name = str(result.get("name") or "")
    artist = str(result.get("artist") or "")
    album = str(result.get("album") or "")
    hay = f"{name} {artist} {album}".lower()
    score = 0
    sim = _name_similarity(want_name, name) if want_name else 0.0
    if want_name:
        if sim >= 0.6:
            score += 3
        elif sim < 0.45:
            # 名字都不像，多半是接口瞎给的一首（「不存在的歌名」也能搜出东西）
            score -= 3
    if want_artist and want_artist.lower() in hay:
        score += 5
    # 明显是二创/翻唱的标记：扣分
    for bad in ("cover", "翻唱", "remix", "伴奏", "instrumental", "beat", "dj", "纯音乐", "片段"):
        if bad in hay:
            score -= 4
    # 名字里出现 [Free] 这类素材包
    if name.startswith("[") or "免费" in name:
        score -= 3
    return score


def _jkapi_get(params: Dict[str, str], timeout: float, tls_fallback: bool = True) -> Optional[dict]:
    """同步请求 jkapi；TLS 证书链缺失时按需降级重试一次。"""
    try:
        resp = requests.get(JKAPI_URL, params=params, timeout=timeout, headers={"User-Agent": _UA})
        resp.encoding = resp.apparent_encoding or "utf-8"
        return json.loads(resp.text)
    except requests.exceptions.SSLError:
        if not tls_fallback:
            raise
        import urllib3

        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
        resp = requests.get(
            JKAPI_URL, params=params, timeout=timeout,
            headers={"User-Agent": _UA}, verify=False,
        )
        resp.encoding = resp.apparent_encoding or "utf-8"
        return json.loads(resp.text)


async def _jkapi_probe(
    keyword: str,
    api_key: str,
    plat: str = "qq",
    timeout: float = 20.0,
    tls_fallback: bool = True,
    diag: Optional[Dict[str, Any]] = None,
    deep: bool = False,
) -> List[Dict[str, Any]]:
    """多平台试探 jkapi，返回按相关度降序的候选列表（可能是空列表）。

    分两轮、**并发**探测（原来是串行，jkapi 某个平台超时会把整次搜索拖到 2 分钟）：

    * 第一轮：首选平台 ``plat``（qq）＋最多 2 个候选关键词，并发发出去；
      命中歌手就立刻返回，不再打扰别的平台。
    * 第二轮：其它平台（kg → kw → wy）＋同样 2 个候选，并发发出，最多 4 个在飞。

    单次请求超时被压到 8 秒（jkapi 正常 1 秒就回，超时基本等于挂了），
    所以最坏情况 ≈ 16 秒就会给出结论，用户不至于干等两分钟。

    每项形如 ``{"name","artist","album","url","platform","score"}``。
    ``diag`` 是个可选字典，用来回传试过什么、最后为什么失败（给用户看的提示）。
    """
    kw = clean_keyword(keyword)
    if not kw or not api_key:
        if diag is not None and not api_key:
            diag["reason"] = "没配 jkapi key"
        return []

    want_name, want_artist = _split_name_artist(kw)
    # 试探顺序：完整串（带下划线）→ 只取歌名 → 歌名_歌手
    candidates: List[str] = []

    def _add(s: str) -> None:
        s = re.sub(r"\s+", "_", s.strip())
        s = s.strip("_")
        if s and s not in candidates:
            candidates.append(s)

    _add(kw)
    if want_name and want_name != kw:
        _add(want_name)
    if want_name and want_artist:
        _add(f"{want_name}_{want_artist}")
    _add(re.sub(r"[（(\[].*?[)）\]]", "", kw))
    candidates = candidates[:2]

    plats: List[str] = []
    for p in (plat, *JKAPI_PLATFORMS):
        p = (p or "").strip().lower()
        if p and p not in plats:
            plats.append(p)

    # jkapi 正常 1 秒内就回；超时的基本是挂了，别用 20 秒去等
    per_timeout = max(4.0, min(float(timeout or 20.0), 8.0))
    sem = asyncio.Semaphore(4)

    found: List[Dict[str, Any]] = []
    best: Optional[Dict[str, Any]] = None
    best_score = -999
    tried: List[str] = []
    last_error = ""
    artist_hit = False

    async def _one(p: str, cand: str) -> None:
        nonlocal best, best_score, last_error, artist_hit
        params = {"name": cand, "plat": p, "type": "json", "apiKey": api_key}
        tried.append(f"{p}:{cand}")
        data = None
        async with sem:
            try:
                data = await asyncio.to_thread(_jkapi_get, params, per_timeout, tls_fallback)
            except Exception as exc:  # noqa: BLE001
                last_error = f"{type(exc).__name__}: {exc}"
                return
        if not isinstance(data, dict) or data.get("code") != 1:
            if isinstance(data, dict) and data.get("msg"):
                last_error = f"{p} 返回 {data.get('msg')}"
            return
        url = str(data.get("music_url") or "").strip()
        if not url:
            last_error = f"{p} 没给直链"
            return
        item = {
            "name": str(data.get("name") or cand),
            "artist": str(data.get("artist") or ""),
            "album": str(data.get("album") or ""),
            "url": url,
            "platform": f"jkapi-{p}",
        }
        item["score"] = _score(item, want_name, want_artist)
        if not any(x["url"] == url for x in found):
            found.append(item)
        if item["score"] > best_score:
            best, best_score = item, item["score"]
        if want_artist and want_artist.lower() in f"{item['name']} {item['artist']}".lower():
            artist_hit = True

    # ---------------------------------------------------------------- 第一轮
    await asyncio.gather(*(_one(plats[0], c) for c in candidates))

    # ---------------------------------------------------------------- 第二轮
    # deep=True（搜索备用音源时用）不管第一轮成不成功都多探几个平台，
    # 因为「搜到」不等于「放得出来」——加密音源要靠下一个候选救场。
    if deep or (not artist_hit and not any(x["score"] > 0 for x in found)):
        others = plats[1:]
        if others:
            await asyncio.gather(*(_one(p, c) for p in others for c in candidates))

    found.sort(key=lambda x: (-x.get("score", 0), -_host_rank(str(x.get("url") or "")),
                              0 if x.get("platform") == f"jkapi-{plat}" else 1))

    if diag is not None:
        diag["jkapi"] = {"ok": "" if best is None else best.get("platform"), "tried": tried, "error": last_error}
    # 只找到明显不相关的歌：宁可不回，也别唱错歌
    if best is not None and best.get("score", 0) <= 0:
        if diag is not None:
            diag["jkapi"]["error"] = f"只找到不相关的歌（{best.get('name')} - {best.get('artist')}）"
        return []
    return [x for x in found if x.get("score", 0) > 0]


def _host_rank(url: str) -> int:
    """同等相关度时，优先试**通常能直接播**的源。

    实测：jkapi 的酷我链接（``kw-er.kuwo.cn/.../trackmedia/...``）经常是加密音频，
    ffmpeg 解不出来；QQ 音源（``aqqmusic.tc.qq.com``）和网易（``*.music.126.net``）
    基本都能直接播。所以按这个顺序排，可以少下一个几十 MB 的废文件。
    """
    u = (url or "").lower()
    if "aqqmusic.tc.qq.com" in u or "music.126.net" in u:
        return 3
    if "kuwo.cn" in u:
        return 1
    return 2


async def search_jkapi(
    keyword: str,
    api_key: str,
    plat: str = "qq",
    timeout: float = 20.0,
    tls_fallback: bool = True,
    diag: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """按歌名搜歌，返回最匹配的一条（含 music_url 直链）。失败返回 None。

    会依次试 ``plat`` 加 ``JKAPI_PLATFORMS`` 里的其它平台（qq → kg → kw → wy），
    因为 jkapi 单个平台会抽风/缺歌；网络异常则同一平台重试一次。
    """
    items = await _jkapi_probe(keyword, api_key, plat=plat, timeout=timeout,
                               tls_fallback=tls_fallback, diag=diag)
    return items[0] if items else None


async def search_jkapi_all(
    keyword: str,
    api_key: str,
    plat: str = "qq",
    timeout: float = 20.0,
    limit: int = 6,
) -> List[Dict[str, Any]]:
    """同上，但把**所有**相关的结果都返回（去重、按相关度降序）。

    用途：某个平台的直链是加密的/放不出来时，插件可以拿下一个候选重试，
    而不是直接跟用户说「翻唱失败」。
    """
    items = await _jkapi_probe(keyword, api_key, plat=plat, timeout=timeout, diag=None, deep=True)
    return items[: max(1, limit)]


def _bili_cookie() -> str:
    """B 站搜索接口对无 cookie 的请求会回 412，随便给个 buvid3 就能过。"""
    import uuid

    buvid3 = uuid.uuid4().hex.upper() + "infoc"
    return f"buvid3={buvid3}-infoc; b_nut=1700000000"


BILI_VIEW_URL = "https://api.bilibili.com/x/web-interface/view"
BILI_PLAYURL_URL = "https://api.bilibili.com/x/player/playurl"
BILI_REFERER = "https://www.bilibili.com/"


def bili_headers(referer: str = "") -> Dict[str, str]:
    """下载 B 站音轨要带的请求头。

    只带 ``Referer`` 不够：aiohttp 默认 UA 是 ``Python/3.x aiohttp/...``，
    B 站 CDN 对这种 UA 会 403（实测：探测用 requests 带 UA 能过，
    真下载用 aiohttp 默认 UA 就 403，于是白白掉回 jkapi）。
    """
    return {
        "User-Agent": _UA,
        "Referer": referer or BILI_REFERER,
        "Cookie": _bili_cookie(),
    }


async def _probe_range(url: str, headers: Dict[str, str], timeout: float = 8.0) -> bool:
    """用 1 字节的 Range 请求确认这条 URL 真能下（B 站 CDN 的收费音轨会回 403）。"""
    def _do() -> bool:
        resp = requests.get(url, headers={**headers, "Range": "bytes=0-1"},
                            timeout=timeout, stream=True)
        try:
            return resp.status_code in (200, 206)
        finally:
            resp.close()

    try:
        return await asyncio.to_thread(_do)
    except Exception as exc:  # noqa: BLE001
        LOG.debug("[翻唱] B 站音轨探测失败: %s: %s", type(exc).__name__, exc)
        return False


async def bilibili_audio_url(bv: str, timeout: float = 15.0) -> Optional[Dict[str, str]]:
    """把 BV 号换成**能直接下载**的音频直链。

    为什么需要它：Pro 后端只吃 ``http(s)://`` 直链（喂 BV 号会直接
    ``直链必须以 http:// 或 https:// 开头！``），而搜索兜底只能给出 BV。

    分两步：``view`` 拿 cid → ``playurl``（``fnval=16`` 要 DASH）拿音频轨。
    B 站 CDN 有防盗链，返回的 ``referer`` 必须在下载时带上，否则 403。
    """
    vid = (bv or "").strip()
    if not vid:
        return None
    if vid.lower().startswith(("bv", "av")) is False and "bilibili.com" not in vid.lower():
        return None
    headers = {"User-Agent": _UA, "Referer": BILI_REFERER, "Cookie": _bili_cookie()}

    bvid = vid
    if "bilibili.com" in vid.lower() or vid.lower().startswith("av"):
        # 也接受 av 号 / 完整视频链接
        m = re.search(r"(BV[0-9A-Za-z]+)", vid)
        if m:
            bvid = m.group(1)
        elif "bilibili.com" in vid.lower():
            return None

    async def _get(url: str, params: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        try:
            resp = await asyncio.to_thread(requests.get, url, params=params,
                                           timeout=timeout, headers=headers)
            payload = json.loads(resp.text)
        except Exception as exc:  # noqa: BLE001
            LOG.debug("[翻唱] B 站接口失败 %s: %s: %s", url, type(exc).__name__, exc)
            return None
        if not isinstance(payload, dict) or payload.get("code") != 0:
            LOG.info("[翻唱] B 站接口返回 code=%s msg=%s",
                     payload.get("code") if isinstance(payload, dict) else "?",
                     (payload or {}).get("message") if isinstance(payload, dict) else "")
            return None
        return payload.get("data") or {}

    view = await _get(BILI_VIEW_URL, {"bvid": bvid})
    if not view:
        return None
    cid = view.get("cid") or ((view.get("pages") or [{}])[0] or {}).get("cid")
    if not cid:
        return None
    title = str(view.get("title") or "")

    play = await _get(BILI_PLAYURL_URL, {"bvid": bvid, "cid": cid, "fnval": 16, "fourk": 1})
    if not play:
        return None

    candidates: List[str] = []
    dash = play.get("dash") or {}
    audios = dash.get("audio") or []
    if isinstance(audios, list):
        # 码率从高到低排，码率最高的不通就退而求其次（低码率那几条常常是免费的）
        for a in sorted(audios, key=lambda x: int((x or {}).get("bandwidth") or 0), reverse=True):
            for key in ("baseUrl", "base_url"):
                u = str((a or {}).get(key) or "")
                if u:
                    candidates.append(u)
            for bu in ((a or {}).get("backupUrl") or (a or {}).get("backup_url") or []):
                if bu:
                    candidates.append(str(bu))
    if not candidates:
        for d in (play.get("durl") or []):
            u = str((d or {}).get("url") or "")
            if u:
                candidates.append(u)
    if not candidates:
        return None

    # mcdn（P2P 边缘节点，:8082）经常「刚探通、下一秒就 403/超时」，
    # 官方 upos 源稳得多，所以按「官方源优先、mcdn 垫底」排一下再探。
    def _rank(u: str) -> int:
        low = u.lower()
        if "mcdn" in low or ":8082" in low:
            return 2
        if "bilivideo.com" in low or "bilivideo.cn" in low:
            return 0
        return 1

    ordered = sorted(dict.fromkeys(candidates), key=_rank)

    # 探一下真能不能下。大会员 / 版权受限的曲子 playurl 照样给 url，但下载直接 403
    # ——与其把这种链接丢给后端、让用户等 4 分钟换来一句「翻唱失败」，
    # 不如这里就换下一条，实在不行就交给 jkapi 兜底。
    for cand in ordered[:6]:
        if await _probe_range(cand, headers, timeout=min(timeout, 8.0)):
            return {"url": cand, "referer": BILI_REFERER, "title": title, "urls": ordered}
    LOG.info("[翻唱] B 站音轨全部下载不通（多半要大会员，或者链接已失效）")
    return None


async def search_bilibili(keyword: str, timeout: float = 15.0,
                          diag: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """B 站搜索，拿 BV 号 + 标题（给只认 BV 的老版后端用）。

    实测 ``/x/web-interface/search/type`` 在无 cookie 时直接 412，
    换 ``/x/web-interface/wbi/search/type`` + buvid3 cookie 就正常返回。
    失败返回 None，原因写进 ``diag["bilibili"]``。
    """
    kw = clean_keyword(keyword)
    if not kw:
        return None
    params = {
        "search_type": "video",
        # 别往关键词里塞「翻唱 伴奏」：RVC 要的是**有人声的原曲**，
        # 加了这样的后缀反而会把纯伴奏、翻唱视频排到前面（实测会挑到
        # 「小石Disco—歌曲伴奏」，人声都没了，翻唱出来等于原样搬伴奏）。
        "keyword": kw,
        "page": 1,
        "page_size": 20,
    }
    headers = {"User-Agent": _UA, "Referer": "https://www.bilibili.com/",
               "Cookie": _bili_cookie()}
    items: List[Any] = []
    last_error = ""
    for url in (BILI_WBI_SEARCH_URL, BILI_SEARCH_URL):
        try:
            resp = await asyncio.to_thread(requests.get, url, params=params,
                                           timeout=timeout, headers=headers)
            payload = json.loads(resp.text)
        except Exception as exc:  # noqa: BLE001
            last_error = f"{type(exc).__name__}: {exc}"
            continue
        if not isinstance(payload, dict):
            last_error = "返回不是 JSON"
            continue
        if payload.get("code") != 0:
            last_error = f"code={payload.get('code')} {payload.get('message') or payload.get('msg') or ''}".strip()
            continue
        got = ((payload.get("data") or {}).get("result") or [])
        if not isinstance(got, list) or not got:
            # wbi 接口偶尔 code=0 但结果为空（没有 w_rid 签名时就会这样），换普通接口再来
            last_error = last_error or "搜索结果为空"
            continue
        items = got
        break
    if not items:
        if diag is not None:
            diag["bilibili"] = last_error or "请求失败"
        return None

    want_name, want_artist = _split_name_artist(kw)
    best = None
    best_score = -999
    for it in items:
        title = re.sub(r"<[^>]+>", "", str(it.get("title") or ""))
        bvid = str(it.get("bvid") or "")
        if not bvid:
            continue
        score = 0
        if want_name:
            # B 站标题是长句（「难绷！日本大学唱《雨爱》…」），用「歌名是否出现在标题里」判断
            if _norm(want_name) and _norm(want_name) in _norm(title):
                score += 3
            else:
                score -= 3
        if want_artist and want_artist.lower() in title.lower():
            score += 5
        # RVC 要「有人声的原曲」：纯伴奏/纯音乐/翻唱版都不合适（换音色没声可换），
        # 反应视频/教学也别要。命中这些词重罚，宁可换下一个候选。
        for bad in ("伴奏", "instrumental", "纯音乐", "无人声", "karaoke", "消音",
                    "翻唱", "cover", "片段", "教程", "教学", "reaction", "解说"):
            if bad in title.lower():
                score -= 4
        # 「AI 翻唱 / AI MV 大赛 / 改编 / 钢琴版」这类二创版本，歌名对但编曲换了，
        # 拿它换音色出来不是用户点的那首歌（实测「雨爱」会被 2 分钟的 AI MV 抢走第一）
        for odd in ("ai ", "ai翻唱", "ai mv", "大赛", "改编", "remix", "dj ", "钢琴",
                    "吉他", "纯人声", "和声版", "男声版", "女声版", "片段版"):
            if odd in title.lower():
                score -= 5
        for good in ("原唱", "official", "mv", "完整版", "无损"):
            if good in title.lower():
                score += 2
        # 时长兜底：把整首歌剪成几十秒片段、或者一个多小时直播回放的，都不适合换音色
        dur = _parse_duration(it.get("duration"))
        if dur:
            if 150 <= dur <= 480:
                score += 3
            elif 90 <= dur < 150:
                score += 1
            elif dur < 60 or dur > 600:
                score -= 3
        # 播放量最能区分「正经原曲」和「二创小视频」：百万播放的基本是原版音频
        try:
            play = int(it.get("play") or 0)
        except (TypeError, ValueError):
            play = 0
        if play >= 1_000_000:
            score += 3
        elif play >= 100_000:
            score += 2
        elif play >= 10_000:
            score += 1
        if score > best_score:
            best_score = score
            best = {
                "bv": bvid,
                "title": title,
                "author": str(it.get("author") or ""),
                "duration": str(it.get("duration") or ""),
                "score": score,
            }
    if best is not None and best.get("score", 0) <= 0:
        if diag is not None:
            diag["bilibili"] = f"只找到不相关的视频（{best.get('title')[:24]}）"
        return None
    return best


def _parse_duration(text: Any) -> int:
    """把 B 站搜索返回的 ``"3:45"`` / ``"1:02:03"`` 转成秒；认不出给 0。"""
    s = str(text or "").strip()
    if not s or ":" not in s:
        return 0
    total = 0
    for part in s.split(":"):
        if not part.isdigit():
            return 0
        total = total * 60 + int(part)
    return total


DEFAULT_SOURCE_ORDER = ("bilibili", "jkapi")


async def resolve_source(
    text: str,
    api_key: str = "",
    plat: str = "qq",
    enable_jkapi: bool = True,
    enable_bilibili: bool = True,
    timeout: float = 20.0,
    order: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """把用户输入解析成后端能吃的音源。

    ``order`` 决定先问谁，默认 **先 B 站再 jkapi**（``DEFAULT_SOURCE_ORDER``）：
    B 站是 DASH 音轨（AAC，通常 192k），比 jkapi 给的那些第三方直链稳定，
    也不容易遇到「加密 mp3」；缺点是要多一步 ``view``+``playurl``。
    想换回去就把配置项 ``music_source_order`` 写成 ``jkapi,bilibili``。

    返回 ``{"ok": bool, "kind": "direct|jkapi|bilibili", "display": str, ...}``：
    - kind=direct   → ``url``
    - kind=jkapi    → ``url`` + ``name``/``artist``
    - kind=bilibili → ``url``（已换好的音频直链）+ ``referer`` + ``bv``/``title``
    """
    raw = (text or "").strip()
    if not raw:
        return {"ok": False, "error": "歌名是空的喵~"}

    if looks_like_audio_url(raw):
        return {"ok": True, "kind": "direct", "url": raw, "display": raw.split("/")[-1][:60]}

    if looks_like_url(raw):
        # 非音频直链：交给后端自己解析（B 站链接 / 网易云链接它自己认）
        return {"ok": True, "kind": "url", "url": raw, "display": raw[:80]}

    diag: Dict[str, Any] = {}

    seq = [str(s).strip().lower() for s in (order or DEFAULT_SOURCE_ORDER)]
    seq = [s for s in seq if s in ("bilibili", "jkapi")]
    if not seq:
        seq = list(DEFAULT_SOURCE_ORDER)

    for src in seq:
        if src == "bilibili" and enable_bilibili:
            item = await search_bilibili(raw, timeout=min(timeout, 15.0), diag=diag)
            if item:
                # B 站只给 BV 号，Pro 后端要 http 直链 —— 这里就换好，
                # 换不出来说明这条视频取不到音轨（番剧/大会员/锁区），继续问下一个源。
                audio = await bilibili_audio_url(item["bv"])
                if audio and audio.get("url"):
                    # 文件名用「用户点的歌名」而不是 B 站长标题，不然文件名叫
                    # 「mv古明地恋唱—小石Disco❤️ 你有爱上恋恋嘛-喵喵翻唱.mp3」
                    label = clean_keyword(raw) or item["title"][:40]
                    LOG.info("[翻唱] B 站命中: %s (%s)", item["title"][:40], item["bv"])
                    return {
                        "ok": True,
                        "kind": "bilibili",
                        "url": audio["url"],
                        "referer": audio.get("referer") or BILI_REFERER,
                        "bv": item["bv"],
                        "title": item["title"],
                        "display": label,
                        "score": item.get("score", 0),
                    }
                LOG.info("[翻唱] B 站视频取不到音轨，换下一个源: %s", item["bv"])
                diag["bilibili"] = f"视频 {item['bv']} 取不到音轨"
        elif src == "jkapi" and enable_jkapi and api_key:
            item = await search_jkapi(raw, api_key, plat=plat, timeout=timeout, diag=diag)
            if item:
                return {
                    "ok": True,
                    "kind": "jkapi",
                    "url": item["url"],
                    "name": item["name"],
                    "artist": item.get("artist", ""),
                    "display": f"{item['name']} - {item.get('artist', '')}".strip(" -"),
                    "score": item.get("score", 0),
                    "platform": item.get("platform", ""),
                }

    # 失败时把「试过什么」带上，不然用户只会看到一句没搜到、无从判断
    hints: List[str] = []
    jk = diag.get("jkapi") or {}
    if jk.get("error"):
        hints.append(f"jkapi: {jk['error']}")
    elif "ok" in jk and not jk.get("ok"):
        hints.append("jkapi 没命中")
    if diag.get("bilibili"):
        hints.append(f"B站: {diag['bilibili']}")
    error = f"没搜到「{clean_keyword(raw)}」喵~"
    if hints:
        error += "\n（" + "；".join(hints)[:180] + "）"
    error += "\n试试「歌名 歌手」写全，或者过几十秒再说一声（搜索接口偶尔抽风）"
    return {"ok": False, "error": error, "diag": diag}
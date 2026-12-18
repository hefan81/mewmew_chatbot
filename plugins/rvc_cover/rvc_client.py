"""RVCSVC-API 后端客户端（Gradio ``/convert`` 端点）。

后端有两种形态，参数个数不一样，所以这里**先探测签名再拼参数**：

- **原版 / 旧版**（仓库 CCYellowStar2/RVCSVC-API 的 ``app_rvc.py``）：
  ``convert(song_name_src, key_shift, vocal_vol, inst_vol,
  model_dropdown, reverb_intensity, delay_intensity, uvr_choice)`` —— 共 8 个参数。
  第一个参数只认「网易云 id / 网易云链接 / B 站 BV 号或视频链接」，**不认 mp3 直链**。
- **Pro / 整合包版**（MercyForU 的 RVCSVC-API-Pro）：共 19 个参数，多出 f0_method、
  自适应变调、舒适区、清唱模式、双声道（分声部）、upload_file、伴唱相关参数，
  并且第一个参数叫 ``direct_link``，**可以直接吃音频直链**。

调用协议（Gradio 5/6 一致）：

1. ``POST {base}/gradio_api/call/convert``，body ``{"data": [...]}`` → ``{"event_id": "..."}``
2. ``GET  {base}/gradio_api/call/convert/{event_id}``，SSE 流：
   每帧 ``event: <name>`` + ``data: <json>``，直到 ``event: complete``
3. complete 的 data[0] 是音频文件路径，或 ``{"path": ..., "url": ...}``
4. 本地路径再用 ``GET {base}/gradio_api/file={path}`` 取回

实测（Gradio 6.29.1 / RVCSVC-API-Pro）：``/info`` 挂在 ``/gradio_api/info``，
模型列表走 ``POST /gradio_api/call/show_model``（返回 ``[["a.pth", ...]]``），
``/config`` 里的下拉框在未刷新时是空的，所以别拿它当主路径。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

import aiohttp

LOG = logging.getLogger("rvc_cover.rvc_client")

# 已知参数名 → 逻辑字段。实测 Pro 版（Gradio 6）的 /convert 参数名就是下面这批
# ASCII 名，靠名字精确匹配最稳；标签是中文，模糊匹配容易误命中（例如
# "adaptive_shift" 会被 "shift" 之类的关键词带偏），所以精确表优先。
_EXACT_ROLES: Dict[str, str] = {
    "direct_link": "source",          # Pro：吃 mp3 直链
    "song_name_src": "source",        # 原版：只认网易云 id / BV 号
    "song_name": "source",
    "audio_path": "source",
    "key_shift": "key_shift",
    "vocal_vol": "vocal_vol",
    "inst_vol": "inst_vol",
    "model_dropdown": "model",
    "api_model_name": "model",
    "reverb_intensity": "reverb",
    "delay_intensity": "delay",
    "uvr_choice": "uvr",
    "f0_method": "f0_method",
    "adaptive_shift": "adaptive",
    "comfort_low": "comfort_low",
    "comfort_high": "comfort_high",
    "a_capella": "a_capella",
    "dual_channel": "split_duet",     # Pro 里分声部叫 dual_channel
    "split_duet": "split_duet",
    "upload_file": "upload",
    "harmony_model": "harmony_model",
    "harmony_comfort_low": "harmony_low",
    "harmony_comfort_high": "harmony_high",
    "harmony_vol": "harmony_vol",
}

# 兜底模糊匹配用的关键词（精确名没命中时才会走到这里）
_ROLE_HINTS: Dict[str, Tuple[str, ...]] = {
    "source": ("song_name_src", "song_name", "direct_link", "source", "音频", "网易云", "歌曲", "链接"),
    "upload": ("upload", "上传", "file_path", "audio_file"),
    "key_shift": ("key_shift", "升降调", "变调"),
    "vocal_vol": ("vocal_vol", "人声音量"),
    "inst_vol": ("inst_vol", "伴奏音量"),
    "model": ("model_dropdown", "api_model_name", "模型"),
    "reverb": ("reverb", "混响"),
    "delay": ("delay", "回声"),
    "uvr": ("uvr", "分离"),
    "f0_method": ("f0_method",),
    "adaptive": ("adaptive", "自适应"),
    "comfort_low": ("comfort_low",),
    "comfort_high": ("comfort_high",),
    "a_capella": ("capella", "清唱"),
    "split_duet": ("dual_channel", "split_duet", "分声部"),
    "harmony_model": ("harmony_model", "伴唱音色"),
    "harmony_low": ("harmony_comfort_low", "harmony_low"),
    "harmony_high": ("harmony_comfort_high", "harmony_high"),
    "harmony_vol": ("harmony_vol", "伴唱音量"),
}

# 模糊匹配时的判定顺序：先长后短，避免 harmony_comfort_low 被 comfort_low 抢走
_FUZZY_ORDER: Tuple[str, ...] = (
    "harmony_model", "harmony_low", "harmony_high", "harmony_vol",
    "adaptive", "f0_method", "a_capella", "split_duet", "upload",
    "comfort_low", "comfort_high", "key_shift", "vocal_vol", "inst_vol",
    "reverb", "delay", "uvr", "model", "source",
)

# 探测不到签名时的兜底（按两种已知版本的实际顺序）
_FALLBACK_PRO: List[str] = [
    "source", "key_shift", "vocal_vol", "inst_vol", "model", "reverb", "delay",
    "uvr", "f0_method", "adaptive", "comfort_low", "comfort_high", "a_capella",
    "split_duet", "upload", "harmony_model", "harmony_low", "harmony_high",
    "harmony_vol",
]
_FALLBACK_LEGACY: List[str] = [
    "source", "key_shift", "vocal_vol", "inst_vol", "model", "reverb", "delay", "uvr",
]

# 按语义角色强制类型：Gradio 的 python_type 有时探不到（老版本 / 自定义组件），
# 这时候还得靠角色本身兜住，否则 True 会被 str() 成 "True"、0 会被写成 ""。
_BOOL_ROLES: Tuple[str, ...] = ("adaptive", "a_capella", "split_duet")
_INT_ROLES: Tuple[str, ...] = ("key_shift",)
_FLOAT_ROLES: Tuple[str, ...] = (
    "vocal_vol", "inst_vol", "reverb", "delay", "harmony_vol",
)


class RvcError(RuntimeError):
    """后端返回的业务错误（用于给用户看的中文提示）。"""


def _norm_type(ptype: Any) -> str:
    if isinstance(ptype, dict):
        return str(ptype.get("type") or "")
    return str(ptype or "")


def _literal_choices(ptype: str) -> List[str]:
    """从 ``Literal['a', 'b']`` 这种类型串里抠出候选值。"""
    m = re.match(r"\s*Literal\[(.*)\]\s*$", ptype or "", re.S)
    if not m:
        return []
    out: List[str] = []
    for single, double in re.findall(r"'([^']*)'|\"([^\"]*)\"", m.group(1)):
        val = single or double
        if val:
            out.append(val)
    return out


class RvcClient:
    """一个后端实例的客户端；签名与模型列表都会缓存。"""

    def __init__(
        self,
        base_url: str,
        request_timeout: float = 600.0,
        probe_timeout: float = 3.0,
    ) -> None:
        self.base_url = (base_url or "").rstrip("/")
        self.request_timeout = float(request_timeout)
        self.probe_timeout = float(probe_timeout)
        self._api_prefix: Optional[str] = None       # "gradio_api" 或 ""（更老的 Gradio）
        self._roles: Optional[List[str]] = None      # 下标 → 逻辑字段
        self._params_meta: List[dict] = []           # /info 里的原始参数表（含类型/默认值）
        self._sig_ts: float = 0.0
        self._models: List[str] = []
        self._models_ts: float = 0.0

    # ------------------------------------------------------------------ 基础
    @property
    def ready(self) -> bool:
        return bool(self.base_url)

    def _url(self, path: str) -> str:
        prefix = self._api_prefix
        if prefix is None:
            prefix = "gradio_api"
        return f"{self.base_url}/{prefix}/{path.lstrip('/')}" if prefix else f"{self.base_url}/{path.lstrip('/')}"

    async def health(self) -> Tuple[bool, str]:
        """2 秒内探一次根路径，区分「没起来」和「起来了但坏了」。"""
        if not self.ready:
            return False, "没有配置后端地址"
        timeout = aiohttp.ClientTimeout(total=self.probe_timeout)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as s:
                async with s.get(self.base_url + "/") as r:
                    if r.status >= 500:
                        return False, f"后端内部错误 HTTP {r.status}"
                    return True, f"HTTP {r.status}"
        except asyncio.TimeoutError:
            return False, "连接超时"
        except Exception as e:  # noqa: BLE001 - 网络错误种类太多
            return False, f"{type(e).__name__}: {e}"

    # ------------------------------------------------------- 签名 / 模型探测
    async def _get_json(self, path: str, timeout: float = 8.0) -> Optional[Any]:
        t = aiohttp.ClientTimeout(total=timeout)
        try:
            async with aiohttp.ClientSession(timeout=t) as s:
                async with s.get(self._url(path)) as r:
                    if r.status != 200:
                        return None
                    return await r.json(content_type=None)
        except Exception:  # noqa: BLE001
            return None

    async def load_signature(self, force: bool = False) -> List[str]:
        """读出 ``/convert`` 的参数顺序，映射成逻辑字段列表。"""
        if self._roles and not force and time.time() - self._sig_ts < 600:
            return self._roles

        for prefix in ("gradio_api", ""):
            self._api_prefix = prefix
            info = await self._get_json("info")
            if not isinstance(info, dict):
                continue
            endpoints = info.get("named_endpoints") or {}
            ep = endpoints.get("/convert") or endpoints.get("convert")
            if not isinstance(ep, dict):
                continue
            params = ep.get("parameters") or []
            if not isinstance(params, list) or not params:
                continue
            roles = self._map_params(params)
            if roles:
                self._roles = roles
                self._params_meta = params
                self._sig_ts = time.time()
                return roles

        # 探测失败：按 Pro 顺序兜底（整合包都是 Pro），再不行还有 legacy
        if self._api_prefix is None:
            self._api_prefix = "gradio_api"
        self._roles = list(_FALLBACK_PRO)
        self._params_meta = []
        self._sig_ts = time.time()
        return self._roles

    @staticmethod
    def _map_params(params: List[dict]) -> List[str]:
        """把 Gradio 参数表映射成逻辑字段；未识别的段用 ``unknown``。"""
        roles: List[str] = []
        used: set = set()
        for p in params:
            if not isinstance(p, dict):
                roles.append("unknown")
                continue
            name = str(p.get("parameter_name") or "").strip().lower()
            label = str(p.get("label") or "").lower()
            hit = _EXACT_ROLES.get(name, "")
            if hit and hit in used:
                hit = ""
            if not hit:
                hay = f"{name} {label}"
                for role in _FUZZY_ORDER:
                    if role in used:
                        continue
                    if any(h in hay for h in _ROLE_HINTS[role]):
                        hit = role
                        break
            if hit:
                used.add(hit)
                roles.append(hit)
            else:
                roles.append("unknown")
        return roles

    @property
    def supports_direct_link(self) -> bool:
        """第一个参数是否吃得下 mp3 直链（Pro 版才支持）。"""
        roles = self._roles or []
        if not roles or roles[0] != "source":
            return False
        # 出现 f0/adaptive/清唱/上传 说明是 Pro 版；原版只有 8 个参数
        return any(r in roles for r in ("f0_method", "adaptive", "a_capella", "upload", "split_duet"))

    async def _call_sse(
        self, endpoint: str, data: Optional[List[Any]] = None, timeout: float = 60.0
    ) -> Optional[Any]:
        """调一个「一次性出结果」的 Gradio API（POST 拿 event_id，再读 SSE）。

        实测 ``/show_model`` 返回 ``[["a.pth", "b.pth"]]``；失败返回 None。
        """
        prefixes = [self._api_prefix] if self._api_prefix is not None else ["gradio_api", ""]
        payload = {"data": data or []}
        for prefix in prefixes:
            base = f"{self.base_url}/{prefix}" if prefix else self.base_url
            try:
                async with aiohttp.ClientSession(
                    timeout=aiohttp.ClientTimeout(total=timeout, connect=10.0)
                ) as s:
                    async with s.post(f"{base}/call/{endpoint}", json=payload) as r:
                        if r.status != 200:
                            continue
                        info = await r.json(content_type=None)
                    event_id = info.get("event_id") if isinstance(info, dict) else None
                    if not event_id:
                        continue
                    event_name = ""
                    async with s.get(f"{base}/call/{endpoint}/{event_id}") as r:
                        if r.status != 200:
                            continue
                        async for raw_line in r.content:
                            line = raw_line.decode("utf-8", "ignore").strip()
                            if not line:
                                continue
                            if line.startswith("event:"):
                                event_name = line[6:].strip()
                                continue
                            if not line.startswith("data:"):
                                continue
                            body = line[5:].strip()
                            if event_name == "error":
                                return None
                            if event_name == "complete":
                                try:
                                    return json.loads(body)
                                except json.JSONDecodeError:
                                    return None
                    return None
            except Exception:  # noqa: BLE001
                continue
        return None

    async def list_models(self, force: bool = False) -> List[str]:
        """取后端可用的模型名（先问 ``/show_model``，再退回扫 ``/config``）。"""
        if self._models and not force and time.time() - self._models_ts < 300:
            return self._models
        models: List[str] = []

        arr = await self._call_sse("show_model")
        if isinstance(arr, list) and arr:
            first = arr[0]
            if isinstance(first, list):
                models = [str(x) for x in first if x and str(x) != "无可用模型"]
            elif isinstance(first, str) and first:
                models = [first]

        if not models:
            # 兜底：扫 /config 里所有带 choices 的控件，挑像模型文件的项
            cfg = await self._get_json("config", timeout=10.0)
            if isinstance(cfg, dict):
                for comp in cfg.get("components") or []:
                    if not isinstance(comp, dict):
                        continue
                    props = comp.get("props") or {}
                    vals: List[str] = []
                    for ch in props.get("choices") or []:
                        if isinstance(ch, (list, tuple)) and len(ch) >= 2:
                            vals.append(str(ch[1]))
                        elif isinstance(ch, str):
                            vals.append(ch)
                    vals = [v for v in vals if v and v != "无可用模型"]
                    if vals and all(v.lower().endswith((".pth", ".pt", ".index")) for v in vals):
                        models = vals
                        break
        self._models = models
        self._models_ts = time.time()
        return models

    # ------------------------------------------------------------------ 上传
    async def upload(self, local_path: str, timeout: float = 120.0) -> Optional[str]:
        """把本地音频塞进后端的 Gradio 缓存，返回后端侧路径。

        Gradio 6 不允许直接把客户端本地绝对路径当文件参数传（会报
        "cannot move ... because it was not uploaded by a user"），必须走
        ``POST /gradio_api/upload`` 的 multipart 上传，再把返回的服务器路径
        作为 ``upload_file`` 传回去。bot 与后端同机，所以这条路径后端能读到。
        """
        if not os.path.isfile(local_path):
            return None
        prefixes = [self._api_prefix] if self._api_prefix is not None else ["gradio_api", ""]
        for prefix in prefixes:
            base = f"{self.base_url}/{prefix}" if prefix else self.base_url
            try:
                t = aiohttp.ClientTimeout(total=timeout)
                async with aiohttp.ClientSession(timeout=t) as s:
                    with open(local_path, "rb") as fh:
                        data = aiohttp.FormData()
                        data.add_field(
                            "files",
                            fh,
                            filename=os.path.basename(local_path),
                            content_type="application/octet-stream",
                        )
                        async with s.post(f"{base}/upload", data=data) as r:
                            if r.status != 200:
                                continue
                            arr = await r.json(content_type=None)
                    if isinstance(arr, list) and arr and isinstance(arr[0], str):
                        return arr[0]
            except Exception:  # noqa: BLE001
                continue
        return None

    # ------------------------------------------------------------------ 转换
    def _coerce_value(self, meta: Optional[dict], value: Any) -> Any:
        """按参数类型把值调成后端能接受的形状。

        重点：Gradio 的 ``Literal[...]``（下拉框）不接受 ``''`` 或不在候选里的值，
        所以空值/非法值一律回落到第一个候选；bool/number 也按类型归一。
        """
        meta = meta or {}
        t = _norm_type(meta.get("python_type"))
        choices = _literal_choices(t)
        if choices:
            sval = "" if value is None else str(value)
            return sval if sval in choices else choices[0]
        if "bool" in t:
            if isinstance(value, str):
                return value.strip().lower() in ("1", "true", "yes", "on")
            return bool(value) if value is not None else False
        if any(k in t for k in ("int", "float", "number")):
            try:
                if isinstance(value, bool):
                    return 1 if value else 0
                if isinstance(value, (int, float)):
                    return type(value)(value)
                text = str(value).strip()
                return int(text) if text.lstrip("-").isdigit() else float(text)
            except (TypeError, ValueError):
                return 0
        if "file" in t:
            if value in (None, ""):
                return None
            # Gradio 6 的 gr.File 参数要求 FileData 形状；少了 meta 会直接 400：
            # "The 'meta' field must be explicitly provided in the input data and
            #  be equal to {'_type': 'gradio.FileData'}"
            return {"path": str(value), "meta": {"_type": "gradio.FileData"}}
        if value is None:
            return ""
        return value if isinstance(value, str) else str(value)

    def _build_data(
        self, roles: List[str], values: Dict[str, Any], params_meta: Optional[List[dict]] = None
    ) -> List[Any]:
        """按探测到的顺序把字段值摊成 Gradio 的 data 数组。"""
        meta_list = params_meta or []
        data: List[Any] = []
        for idx, role in enumerate(roles):
            meta = meta_list[idx] if idx < len(meta_list) else None
            if role == "upload":
                # 上传文件一律包成 FileData：Gradio 6 缺 meta 会直接 400，
                # 而探不到 python_type 时 `_coerce_value` 也认不出这是文件参数
                val = values.get("upload")
                data.append(
                    None if not val else {"path": str(val), "meta": {"_type": "gradio.FileData"}}
                )
                continue
            if role in _BOOL_ROLES and role in values:
                data.append(bool(values[role]))
                continue
            if role in _INT_ROLES and role in values:
                try:
                    data.append(int(values[role] or 0))
                except (TypeError, ValueError):
                    data.append(0)
                continue
            if role in _FLOAT_ROLES and role in values:
                try:
                    data.append(float(values[role] or 0))
                except (TypeError, ValueError):
                    data.append(0.0)
                continue
            if role in values:
                data.append(self._coerce_value(meta, values[role]))
                continue
            if role == "unknown" and meta:
                t = _norm_type(meta.get("python_type"))
                if "bool" in t:
                    data.append(False)
                elif any(k in t for k in ("int", "float", "number")):
                    data.append(0)
                else:
                    ex = meta.get("example_input")
                    data.append("" if ex in (None, "None") else ex)
                continue
            data.append(None)
        return data

    async def convert(
        self,
        source: str,
        model: str = "",
        key_shift: int = 0,
        vocal_vol: float = 0.0,
        inst_vol: float = 0.0,
        reverb: float = 4.0,
        delay: float = 0.0,
        uvr: str = "",
        f0_method: str = "rmvpe",
        adaptive_shift: bool = True,
        comfort_low: str = "A3",
        comfort_high: str = "A5",
        a_capella: bool = False,
        split_duet: bool = False,
        upload_file: Optional[str] = None,
        harmony_model: str = "",
        harmony_low: str = "A3",
        harmony_high: str = "A5",
        harmony_vol: float = 0.0,
        on_progress: Optional[Callable[[str], None]] = None,
    ) -> Dict[str, Any]:
        """提交一次翻唱任务并等到完成。

        返回 ``{"ok": True, "file_url": ...}`` 或 ``{"ok": False, "error": "..."}``。
        """
        if not self.ready:
            return {"ok": False, "error": "没有配置后端地址"}

        roles = await self.load_signature()
        values: Dict[str, Any] = {
            "source": source,
            "upload": upload_file,
            "key_shift": int(key_shift),
            "vocal_vol": float(vocal_vol),
            "inst_vol": float(inst_vol),
            "model": model,
            "reverb": float(reverb),
            "delay": float(delay),
            "uvr": uvr,
            "f0_method": f0_method,
            "adaptive": bool(adaptive_shift),
            "comfort_low": comfort_low,
            "comfort_high": comfort_high,
            "a_capella": bool(a_capella),
            "split_duet": bool(split_duet),
            "harmony_model": harmony_model if split_duet else "",
            "harmony_low": harmony_low if split_duet else "A3",
            "harmony_high": harmony_high if split_duet else "A5",
            "harmony_vol": harmony_vol if split_duet else 0,
        }
        payload_values = {k: v for k, v in values.items() if v is not None}
        data = self._build_data(roles, payload_values, self._params_meta)

        submit_url = self._url("call/convert")
        timeout = aiohttp.ClientTimeout(total=None, connect=10.0)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as s:
                # 1) 提交
                async with s.post(submit_url, json={"data": data}) as r:
                    if r.status != 200:
                        body = (await r.text())[:300]
                        return {"ok": False, "error": f"提交任务失败 HTTP {r.status}: {body}"}
                    info = await r.json(content_type=None)
                if not isinstance(info, dict):
                    return {"ok": False, "error": f"提交返回异常: {info!r}"[:200]}
                event_id = info.get("event_id")
                if not event_id:
                    err = info.get("error") or info
                    return {"ok": False, "error": f"后端未返回 event_id: {err}"[:300]}

                # 2) 等 SSE 完成
                poll_url = f"{submit_url}/{event_id}"
                deadline = time.monotonic() + self.request_timeout
                last_beat = time.monotonic()
                async with s.get(poll_url) as r:
                    if r.status != 200:
                        return {"ok": False, "error": f"轮询失败 HTTP {r.status}"}
                    event_name = ""
                    async for raw_line in r.content:
                        if time.monotonic() > deadline:
                            return {"ok": False, "error": "等待后端超时"}
                        line = raw_line.decode("utf-8", "ignore").strip()
                        if not line:
                            continue
                        if line.startswith("event:"):
                            event_name = line[6:].strip()
                            continue
                        if not line.startswith("data:"):
                            continue
                        payload = line[5:].strip()
                        if event_name == "complete":
                            try:
                                arr = json.loads(payload)
                            except json.JSONDecodeError:
                                return {"ok": False, "error": f"结果解析失败: {payload[:200]}"}
                            return self._parse_result(arr)
                        if event_name == "error":
                            return {"ok": False, "error": f"后端报错: {payload[:300]}"}
                        # generating / heartbeat
                        if on_progress and time.monotonic() - last_beat > 20:
                            last_beat = time.monotonic()
                            try:
                                on_progress(payload[:200])
                            except Exception:  # noqa: BLE001
                                pass
                return {"ok": False, "error": "SSE 流结束但没有 complete 事件"}
        except asyncio.TimeoutError:
            return {"ok": False, "error": "连接后端超时"}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}

    def _parse_result(self, arr: Any) -> Dict[str, Any]:
        """complete 事件的 data 里挖出音频文件。"""
        if not isinstance(arr, list) or not arr:
            return {"ok": False, "error": f"结果为空: {arr!r}"[:200]}
        first = arr[0]
        path = ""
        url = ""
        if isinstance(first, str):
            path = first
        elif isinstance(first, dict):
            path = str(first.get("path") or "")
            url = str(first.get("url") or "")
        elif isinstance(first, (list, tuple)) and first:
            inner = first[0]
            if isinstance(inner, dict):
                path = str(inner.get("path") or "")
                url = str(inner.get("url") or "")
            elif isinstance(inner, str):
                path = inner
        if url:
            return {"ok": True, "remote_url": url, "path": path, "raw": arr}
        if not path:
            return {"ok": False, "error": f"拿不到音频路径: {first!r}"[:200]}
        # 本地后端：/gradio_api/file=<abs path>
        prefix = self._api_prefix or "gradio_api"
        base = f"{self.base_url}/{prefix}/file={path}" if prefix else f"{self.base_url}/file={path}"
        return {"ok": True, "file_url": base, "path": path, "raw": arr}

    async def download(self, file_url: str, dest_path: str, timeout: float = 600.0,
                       headers: Optional[Dict[str, str]] = None) -> bool:
        """把后端产出的文件（或外部音源）抓到本地。

        ``headers`` 用于带防盗链的音源：B 站 CDN 不带 ``Referer`` 会直接 403。
        """
        t = aiohttp.ClientTimeout(total=timeout)
        try:
            async with aiohttp.ClientSession(timeout=t) as s:
                async with s.get(file_url, headers=headers or None) as r:
                    if r.status != 200:
                        LOG.warning("下载失败 status=%s url=%s", r.status, file_url[:90])
                        return False
                    with open(dest_path, "wb") as f:
                        async for chunk in r.content.iter_chunked(1 << 16):
                            f.write(chunk)
            return True
        except Exception as exc:  # noqa: BLE001
            LOG.warning("下载异常 %s: %s url=%s", type(exc).__name__, exc, file_url[:90])
            return False
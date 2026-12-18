"""MemeMixin：darling_chat 按职责拆分出的混入类。"""

import base64
import os
import random
import re
import time
from typing import Dict, List

from .ai_client import (
    darling_chat_text,
)
from .common import (
    LOG,
    _ai,
)
from .text_utils import (
    extract_after_think_tag,
)


class MemeMixin:
    # 「惊讶1」「惊讶2」这类带尾部数字的文件算同一组，统一用基名「惊讶」引用
    _MEME_INDEX_SUFFIX_RE = re.compile(r"^(.*\D)(\d{1,2})$")

    # 模型按提示词输出 [表情包:兴奋] / 【表情包：生气】 都认，取到名字就去发图
    _MEME_MARK_RE = re.compile(
        r"[\[【]\s*(?:表情包|表情|meme)\s*[:：]\s*([^\]】\n]{1,20}?)\s*[\]】]",
        re.IGNORECASE,
    )

    def _meme_dir(self) -> str:
        """表情包目录：配置优先，留空用插件自带的 meme/"""
        d = str(self.get_config("meme_dir") or "").strip()
        if not d:
            d = os.path.join(os.path.dirname(os.path.abspath(__file__)), "meme")
        return d

    def _meme_index_map(self) -> Dict[str, str]:
        """文件名（不含扩展名）-> 绝对路径。目录小，每次现扫，避免缓存过期"""
        d = self._meme_dir()
        try:
            files = os.listdir(d)
        except Exception as e:
            LOG.warning("[表情包] 读不了目录 %s: %s", d, e)
            return {}
        idx: Dict[str, str] = {}
        for f in files:
            stem, ext = os.path.splitext(f)
            if ext.lower() not in (".png", ".jpg", ".jpeg", ".gif", ".webp"):
                continue
            stem = stem.strip()
            if stem:
                idx[stem] = os.path.join(d, f)
        return idx

    def _meme_groups(self) -> Dict[str, List[str]]:
        """基名 -> [绝对路径...]。带尾部数字的文件算同一组（惊讶1/惊讶2 → 惊讶），
        模型只说「惊讶」时随机挑一张发"""
        groups: Dict[str, List[str]] = {}
        for stem, path in self._meme_index_map().items():
            m = self._MEME_INDEX_SUFFIX_RE.match(stem)
            base = (m.group(1).strip() if m else stem) or stem
            groups.setdefault(base, []).append(path)
        for v in groups.values():
            v.sort()
        return groups

    def _meme_hint(self) -> str:
        """喂给模型的"你可以发表情包"提示（文件名即含义，多张同名只报基名）"""
        if not bool(self.get_config("meme_enabled", True)):
            return ""
        groups = self._meme_groups()
        names = sorted(groups.keys())
        if not names:
            return ""
        return (
            "【表情包】回复最后可单独一行写 [表情包:名字] 发图，名字从这些里选："
            + " / ".join(names) + "。\n"
            "带入情绪或态度时（笑、开心、得意、无语、吐槽、生气、委屈、撒娇、"
            "震惊、疑惑、困、害羞、夸人、被夸、被逗…）顺手配一张最贴的，别太保守，一次最多一张。\n"
            "整条只写这一行就等于只发一张图；对方在问问题、要信息、要你做事时，用文字回答。"
        )

    @classmethod
    def _extract_meme_mark(cls, text: str):
        """把回复里的 [表情包:名字] 抠出来，返回 (正文, 名字)；没有就是 (原文, "")"""
        t = text or ""
        m = cls._MEME_MARK_RE.search(t)
        if not m:
            return t, ""
        name = (m.group(1) or "").strip()
        t = cls._MEME_MARK_RE.sub("", t)
        t = re.sub(r"[ \t]+\n", "\n", t)
        t = re.sub(r"\n{2,}", "\n", t).strip()
        return t, name

    _QUESTION_RE = re.compile(
        r"[？?]|吗|呢|多少|怎么|为什么|为何|哪[个里儿]|谁|几点|几号|帮我|能不能|可不可以|是不是|有没有")

    @classmethod
    def _looks_like_question(cls, text: str) -> bool:
        """问句/求助：这种消息不允许用「只发一个表情包」糊弄过去"""
        return bool(cls._QUESTION_RE.search(text or ""))

    @classmethod
    def _is_meow_noise(cls, text: str) -> bool:
        """只有「喵~」这类收尾语气、没有实际内容 → 视为没说话（可以只发表情包）"""
        t = (text or "").strip()
        if not t:
            return True
        return re.sub(r"[喵~\s～!！。.，,、？?…··]", "", t) == ""

    def _take_meme_name(self, text: str):
        """先按 [表情包:名字] 抠；模型偷懒只写了个 [兴奋] 时，用已知表情名兜底。
        抠完只剩「喵~」这种语气词的，当作没有正文（纯表情包回复）。"""
        body, name = self._extract_meme_mark(text)
        if not name:
            t = body or ""
            m = re.search(r"[\[【]\s*([^\]】\n]{1,20}?)\s*[\]】]\s*$", t)
            if not m:
                return body, ""
            cand = (m.group(1) or "").strip()
            if cand in self._meme_index_map() or cand in self._meme_groups():
                body, name = t[: m.start()].rstrip(), cand
            else:
                return body, ""
        if name and self._is_meow_noise(body):
            body = ""
        return body, name

    def _meme_rate_ok(self, chat_key: str) -> bool:
        """频控：同一会话 1 分钟 1 张、10 分钟 5 张（默认值，可在配置里改）"""
        try:
            per_min = int(self.get_config("meme_max_per_minute", 1))
        except Exception:
            per_min = 1
        try:
            per_10min = int(self.get_config("meme_max_per_10min", 5))
        except Exception:
            per_10min = 5
        now = time.time()
        key = str(chat_key)
        bucket = [t for t in (self._meme_sent.get(key) or []) if now - t < 600.0]
        self._meme_sent[key] = bucket
        if per_min > 0 and bucket and (now - bucket[-1]) < (60.0 / per_min):
            return False
        if per_10min > 0 and len(bucket) >= per_10min:
            return False
        return True

    async def _send_meme(self, event, name: str, chat_key: str,
                         is_group: bool = True) -> bool:
        """按名字发一张表情包（本地路径 → base64 兜底），频控在真正发之前判"""
        if not bool(self.get_config("meme_enabled", True)):
            return False
        name = (name or "").strip().strip("[]【】").strip()
        if not name:
            return False
        idx = self._meme_index_map()
        groups = self._meme_groups()
        path = idx.get(name)
        if path:
            # 模型直接写了「惊讶1」这种具体文件名，就发那一张
            pass
        elif name in groups:
            # 「惊讶」有多张（惊讶1/惊讶2）→ 随机挑一张
            path = random.choice(groups[name])
            LOG.info("[表情包] %s 有 %d 张，随手发一张：%s", name, len(groups[name]),
                     os.path.basename(path))
        else:
            # 模型可能写成"兴奋的猫猫""生气的表情"——先按基名模糊匹配，再按文件名
            for k, v in groups.items():
                if k and (k in name or name in k):
                    path, name = random.choice(v), k
                    LOG.info("[表情包] 模糊匹配到「%s」，共 %d 张", k, len(v))
                    break
            if not path:
                for k, v in idx.items():
                    if k and (k in name or name in k):
                        path, name = v, k
                        break
        if not path:
            LOG.info("[表情包] 没有这张（%s），跳过", name[:20])
            return False
        if not self._meme_rate_ok(chat_key):
            LOG.info("[表情包] 频控拦下（%s %s）：%s", "群" if is_group else "私聊",
                     chat_key, name)
            return False
        ok = await self._send_raw_image(event, path, is_group=is_group, as_sticker=True)
        if not ok:
            # 本地路径发不出去就去 base64 再试一次（和改图同款兜底）
            try:
                with open(path, "rb") as f:
                    data = f.read()
                ok = await self._send_raw_image(
                    event, "base64://" + base64.b64encode(data).decode("ascii"),
                    is_group=is_group, as_sticker=True)
            except Exception as e:
                LOG.warning("[表情包] 读文件失败 %s: %s", path, e)
        if ok:
            self._meme_sent.setdefault(str(chat_key), []).append(time.time())
            # 只发一个表情包也算"说过话"：更新群冷却，免得下一条消息立刻又被回
            if is_group:
                try:
                    self._bot_last_reply[str(event.group_id)] = time.time()
                except Exception:
                    pass
            LOG.info("[表情包] 已发出 %s → %s", name, chat_key)
        return ok

    async def _text_answer_for_question(self, question: str, base_url: str, api_key: str,
                                       history_text: str = "") -> str:
        """纯表情包回复撞上问句时的补救：再要一句正经文字（模型偶尔不听话）"""
        try:
            _txt = await _ai(
                darling_chat_text,
                prompt=f"对方刚问你：{question}\n用一两句话正经回答，别发表情包，也别回 SKIP。",
                base_url=base_url,
                api_key=api_key,
                history_text=history_text,
                enable_web_search=False,
                max_output_tokens=200,
                timeout=45.0,
            )
            _txt = (extract_after_think_tag(_txt or "", question) or "").strip()
            if not _txt or _txt.upper().startswith("SKIP"):
                return ""
            return _txt
        except Exception as e:
            LOG.warning("[表情包] 补文字失败: %s", e)
            return ""

"""ContextMixin：darling_chat 按职责拆分出的混入类。"""

import asyncio
import json
import os
import re
import time
from typing import Any, Dict, List

from .ai_client import (
    DEFAULT_CHAT_MODEL,
    DEFAULT_PRO_CHAT_MODEL,
    DEFAULT_SIMPLE_MODEL,
    _fetch_image_bytes,
    _infer_name_from_search,
    ai_judge_hard_task,
    darling_chat_text,
    extract_slang_token,
    fetch_link_page,
    image_search_lookup,
    looks_hard_task,
    web_extract_digest,
    web_search_slang_brief,
)
from .common import (
    LOG,
    _ai,
)
from .text_utils import (
    _HARD_TASK_KEEP_WORDS,
    extract_after_think_tag,
    extract_links,
)


class ContextMixin:
    def _reply_ai_kwargs(self, prompt: str) -> Dict[str, Any]:
        """困难任务 → pro 模型 + 强制开思考 + 调大超时和 token 预算

        普通闲聊返回空 dict，调用方原样走默认（lite 模型、智能分流）。
        判定用的 ``looks_hard_task`` 是粗筛：写代码/报错/贴代码块/长消息等。
        """
        if not self.get_config("hard_task_pro"):
            return {}
        if not looks_hard_task(prompt):
            return {}
        model = str(self.get_config("hard_task_pro_model") or "").strip() or DEFAULT_PRO_CHAT_MODEL
        try:
            timeout = float(self.get_config("hard_task_timeout") or 900)
        except Exception:
            timeout = 900.0
        try:
            max_tokens = int(self.get_config("hard_task_max_tokens") or 32768)
        except Exception:
            max_tokens = 32768
        LOG.info("[困难任务] 切 pro 模型 %s（思考开启，超时 %.0fs，token 上限 %s）",
                 model, timeout, max_tokens)
        return {
            "model_id": model,
            "thinking": True,
            "timeout": timeout,
            "max_output_tokens": max_tokens,
        }

    async def _reply_ai_kwargs_checked(self, prompt: str) -> Dict[str, Any]:
        """粗筛命中困难任务后，再用小模型确认一次，避免闲聊被切成 900 秒思考

        只有粗筛命中才会多花这一趟（qwen3.6-flash、关思考、几十个 token），
        没命中的普通消息照旧直接返回，不增加延迟。
        """
        kwargs = self._reply_ai_kwargs(prompt)
        if not kwargs or not self.get_config("hard_task_judge"):
            return kwargs
        base_url = str(self.get_config("deepseek_base_url") or "").strip()
        api_key = str(self.get_config("deepseek_api_key") or "").strip()
        if not base_url or not api_key:
            return kwargs
        judge_model = (str(self.get_config("hard_task_judge_model") or "").strip()
                       or DEFAULT_SIMPLE_MODEL)
        ok = await asyncio.to_thread(
            ai_judge_hard_task, prompt, base_url, api_key, judge_model)
        if ok:
            LOG.info("[困难任务] 二次判定：确实需要（%s）", judge_model)
            return kwargs
        # 二次判定也会看走眼（实测把"调试…去这个页面再做一遍这个题"判成闲聊），
        # 长指令 + 明确的干活词再保一道，别因为一次误判把真活降级
        text = (prompt or "").strip()
        if len(text) >= 40 and any(w in text for w in _HARD_TASK_KEEP_WORDS):
            LOG.info("[困难任务] 二次判定说不难，但消息较长且含明确任务词，仍按困难处理")
            return kwargs
        LOG.info("[困难任务] 二次判定：只是闲聊，保持默认模型（%s）", judge_model)
        return {}

    _ISEARCH_COOLDOWN = 60.0

    def _schedule_identify_followup(self, event, gid, image_url, image_path,
                                    seen_fact: str, is_group: bool = True) -> None:
        """认角色回完话之后，在后台再跑一次"图搜图"，不占用回复时间"""
        key = str(gid)
        now = time.time()
        if now - float(self._isearch_pending.get(key) or 0) < self._ISEARCH_COOLDOWN:
            return
        self._isearch_pending[key] = now
        try:
            asyncio.create_task(self._identify_followup(
                event, key, image_url, image_path, seen_fact, is_group))
        except Exception as exc:  # noqa: BLE001
            LOG.info("[图搜] 没能启动补正任务（%s）", str(exc)[:100])

    async def _identify_followup(self, event, key: str, image_url: str, image_path,
                                 seen_fact: str, is_group: bool) -> None:
        """后台图搜：搜到确定的角色名、且和刚才说的不一样，就补一句更正

        实测这条链路上 image_search 要 35~200 秒（偶发超时），所以只能放后台：
        先按视觉识别结果正常回复，搜到了再补一句，没搜到就什么都不说。
        """
        try:
            raw = await asyncio.to_thread(_fetch_image_bytes, image_url or "", image_path or "")
            if not raw:
                LOG.info("[图搜] 取图失败，跳过补正")
                return
            base_url = str(self.get_config("deepseek_base_url") or "").strip()
            api_key = str(self.get_config("deepseek_api_key") or "").strip()
            if not (base_url and api_key):
                return
            timeout = float(self.get_config("image_identify_search_timeout") or 240)
            keep = int(self.get_config("image_identify_search_results") or 0)
            LOG.info("[图搜] 后台开搜（超时 %.0fs，结果保留 %s）", timeout,
                     f"前 {keep} 条" if keep else "全部")
            res = await _ai(image_search_lookup, raw, base_url, api_key,
                            DEFAULT_CHAT_MODEL, 512, timeout, keep)
            if not res or not res.get("results"):
                LOG.info("[图搜] 没搜到相似图%s", f"（{res.get('error')}）" if res and res.get("error") else "")
                return
            meta = await _ai(_infer_name_from_search, str(res.get("answer") or ""),
                             [r.get("title", "") for r in res["results"]], base_url, api_key)
            if not meta or meta.get("confident") != "true" or not meta.get("name"):
                LOG.info("[图搜] 搜到了 %d 条相似图，但抽不出确定的角色名", len(res["results"]))
                return
            name = str(meta.get("name") or "").strip()
            work = str(meta.get("work") or "").strip()

            def _plain(s: str) -> str:
                s = re.sub(r"[（(].*?[)）]", "", str(s or ""))
                return re.sub(r"[\s\-—·、,，。.]", "", s).lower()

            if _plain(name) and _plain(name) in _plain(seen_fact):
                LOG.info("[图搜] 结论和刚才一致（%s），不用补话", name)
                return
            LOG.info("[图搜] 补正：%s（%s）↔ 刚才说的是 %s", name, work or "未注明",
                     seen_fact or "没认出来")
            prompt = (
                f"（刚才有人发图问这是谁，你说是「{seen_fact or '没认出来'}」，"
                f"后来你拿图去网上搜了相似图，确认是：{name}"
                + (f"（{work}）" if work else "")
                + "。用一两句话随口补一句更正，像群里接话那样，别解释你怎么搜的，"
                  "别分点，结尾带“喵~”）"
            )
            line = ""
            try:
                line = await _ai(darling_chat_text, prompt=prompt, base_url=base_url,
                                 api_key=api_key, enable_web_search=False,
                                 thinking=False, max_output_tokens=160)
            except Exception as exc:  # noqa: BLE001
                LOG.info("[图搜] 改写补正话术失败（%s）", str(exc)[:100])
            line = (str(line or "").strip()
                    or f"喵喵又去搜了一下这张图，应该是{name}"
                       + (f"（{work}）" if work else "") + "喵~")
            line = extract_after_think_tag(line) or line
            if "喵~" not in line:
                line = line.rstrip() + "喵~"
            await self._send_text_messages(event, line, is_group=is_group)
            LOG.info("[图搜] 补正已发出")
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            LOG.info("[图搜] 补正任务异常（%s）", str(exc)[:160])

    def _link_char_budget(self, model_id: str, hard: bool = False) -> int:
        """每个链接正文的字数预算：困难任务 6000 字，其余 1200 字"""
        model = (model_id or "").lower()
        is_pro = hard or ("pro" in model)
        default = 6000 if is_pro else 1200
        key = "link_read_pro_chars" if is_pro else "link_read_lite_chars"
        try:
            value = int(self.get_config(key) or default)
        except Exception:
            value = default
        return max(200, min(value, 12000))

    def _link_context(self, prompt: str, model_id: str = "", hard: bool = False) -> str:
        """用户消息里有链接时，把正文抓下来垫到 prompt 后面

        本地抓（快、免费）优先；本地判定不合格（JS 页/需登录/导航壳子/PDF）
        再走千问 web_extractor 兜底（慢，但能读）。
        """
        if not self.get_config("link_read_enabled"):
            return prompt
        try:
            limit = int(self.get_config("link_read_max_links") or 2)
        except Exception:
            limit = 2
        links = extract_links(prompt, limit=max(1, min(limit, 5)))
        if not links:
            return prompt
        budget = self._link_char_budget(model_id or DEFAULT_CHAT_MODEL, hard=hard)
        per_link = max(300, budget // len(links))
        try:
            timeout = float(self.get_config("link_read_timeout") or 10)
        except Exception:
            timeout = 10.0
        base_url = str(self.get_config("deepseek_base_url") or "").strip()
        api_key = str(self.get_config("deepseek_api_key") or "").strip()
        chunks: List[str] = []
        got = 0
        fallback = 0
        for link in links:
            page = fetch_link_page(link, max_chars=per_link, timeout=timeout)
            if page.get("ok"):
                got += 1
                chunks.append(f"<{link}>\n{page['text']}")
                continue
            # 本地不合格 → 工具兜底
            digest = ""
            if api_key and self.get_config("link_read_tool_fallback", True):
                LOG.info("[链接] 本地不合格（%s），改用 web_extractor 兜底: %s",
                         page.get("reason") or "unknown", link)
                digest = web_extract_digest(
                    link, base_url=base_url, api_key=api_key,
                    model_id=model_id or DEFAULT_CHAT_MODEL,
                    timeout=float(self.get_config("link_read_tool_timeout") or 120),
                    max_chars=per_link,
                )
            if digest:
                fallback += 1
                chunks.append(f"<{link}>\n{digest}")
            else:
                chunks.append(
                    f"<{link}>\n（喵喵本地没抓到正文（{page.get('reason') or 'unknown'}），"
                    "工具也没读出来，可能需要登录/是纯视频或图片/要 JS 渲染）"
                )
        LOG.info("[链接] 抓取完成 本地 %d 条 / 兜底 %d 条 / 共 %d 条，每条约 %d 字预算（模型 %s）",
                 got, fallback, len(links), per_link, model_id or DEFAULT_CHAT_MODEL)
        block = (
            "\n\n【用户分享的链接正文（喵喵抓的，可能被截断）】"
            "用户问的就是这些链接的内容时，直接依据下面正文回答，不要再凭记忆编，"
            "也不要再说自己打不开；正文里确实没写的部分，再老实说没看到喵~。\n"
            + "\n\n".join(chunks)
        )
        return prompt + block

    def _slang_context(self, prompt: str) -> str:
        """整条消息是个看不懂的拼音缩写/黑话时，先查出圈内语境与配套黑话垫进去

        把"查梗（开思考联网）"和"接话（关思考条件反射）"拆开：
        这里只注入圈内语境和配套接梗词，主回复就能关掉思考秒回，
        不会在思考链里推导出"XX是吧"这种答题腔。
        """
        if not self.get_config("slang_search_enabled", True):
            return prompt
        token = extract_slang_token(prompt)
        if not token:
            return prompt
        base_url = str(self.get_config("deepseek_base_url") or "").strip()
        api_key = str(self.get_config("deepseek_api_key") or "").strip()
        if not base_url or not api_key:
            return prompt
        try:
            timeout = float(self.get_config("slang_search_timeout") or 45)
        except Exception:
            timeout = 45.0
        brief = web_search_slang_brief(
            token, base_url=base_url, api_key=api_key, timeout=timeout,
        )
        if not brief:
            return prompt
        block = (
            f"\n\n【内部暗语提示（{token}）｜只作背景，别把字面意思翻译出来】\n"
            f"{brief}\n"
            "回复时你已经是圈内老熟人：优先用上面列出的配套接梗/黑话缩写，或两三个词的组合连招、反问；"
            "没有就顺着语境吐槽一句。短一点，把词当自己会说的话用。"
        )
        return prompt + block

    def _slang_reply_table_path(self) -> str:
        """本地埋梗表路径；配置留空时用插件的 data/slang_replies.json"""
        raw = str(self.get_config("slang_reply_table_path") or "").strip()
        if raw:
            return raw
        return os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "data", "slang_replies.json")

    def _load_slang_reply_table(self) -> Dict[str, List[str]]:
        """读取「触发词 -> 参考接法」表，支持字符串或字符串列表，按文件 mtime 缓存"""
        path = self._slang_reply_table_path()
        try:
            st = os.stat(path)
            cache = getattr(self, "_slang_reply_cache", None)
            if cache and cache[0] == path and cache[1] == st.st_mtime_ns:
                return cache[2]
            with open(path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            table: Dict[str, List[str]] = {}
            if isinstance(raw, dict):
                for k, v in raw.items():
                    key = str(k).strip()
                    if not key:
                        continue
                    if isinstance(v, str):
                        vals = [v.strip()] if v.strip() else []
                    elif isinstance(v, list):
                        vals = [str(x).strip() for x in v if str(x).strip()]
                    else:
                        continue
                    if vals:
                        table[key] = vals
            self._slang_reply_cache = (path, st.st_mtime_ns, table)
            return table
        except FileNotFoundError:
            self._slang_reply_cache = (path, -1, {})
            return {}
        except Exception as e:
            LOG.warning("[梗表] 读取失败 %s: %s", path, e)
            return {}

    def _slang_reply_context(self, prompt: str, filled: str) -> str:
        """用户消息命中本地埋梗表时，把表里的接法作为参考垫进 prompt"""
        if not self.get_config("slang_reply_enabled", True):
            return filled
        table = self._load_slang_reply_table()
        if not table:
            return filled

        def norm(s: str) -> str:
            return re.sub(r"\s+", "", (s or "").strip().lower()).replace("～", "~")

        msg = norm(prompt)
        if not msg:
            return filled
        hits = []
        for key, replies in table.items():
            nk = norm(key)
            if not nk:
                continue
            if re.fullmatch(r"[a-z0-9]+", nk):
                matched = re.search(r"(?<![a-z0-9])" + re.escape(nk) + r"(?![a-z0-9])", msg)
            else:
                matched = nk in msg
            if matched:
                hits.append((key, replies))
        if not hits:
            return filled
        hits.sort(key=lambda x: len(x[0]), reverse=True)
        lines = []
        for key, replies in hits[:5]:
            choices = " / ".join(f"「{r}」" for r in replies[:3])
            lines.append(f"「{key}」→ {choices}")
        block = (
            "\n\n【梗表参考｜对上了就直接顺着接，别解释这是表】\n"
            + "\n".join(lines)
            + "\n回复时挑一个参考接法，短一点，像群友顺手接梗；不要原样复读触发词，也不用硬凑。"
        )
        LOG.info("[梗表] 命中 %d 条：%s", len(hits), "、".join(k for k, _ in hits[:5]))
        return filled + block

    async def _prepare_reply(self, prompt: str) -> Any:
        """返回 (补好链接正文的 prompt, 给 AI 函数的 kwargs)

        困难任务判定用原始消息，避免抓来的长正文把"长度≥120"的判据顶高。
        抓网页是阻塞 IO，丢到线程池，别卡住事件循环（其它群还要用）。
        """
        kwargs = await self._reply_ai_kwargs_checked(prompt)
        # 注意：链接抓取只看用户原本发的内容。接梗检索的结果里会带"来源"链接，
        # 那些是模型自己给的参考，不该被当成用户分享的链接去抓（曾经白跑 48 秒）。
        filled = prompt
        if self.get_config("link_read_enabled") and extract_links(prompt, limit=1):
            filled = await asyncio.to_thread(self._link_context, prompt,
                                             kwargs.get("model_id", ""), bool(kwargs))
        # 接梗：整条消息就是个看不懂的缩写时，先查出圈内语境与配套黑话（带 24h 内存缓存），
        # 主回复直接关思考秒回。
        if self.get_config("slang_search_deterministic", True) and extract_slang_token(prompt):
            slang_filled = await asyncio.to_thread(self._slang_context, filled)
            if slang_filled != filled and not kwargs:
                kwargs["thinking"] = False
            filled = slang_filled
        filled = self._slang_reply_context(prompt, filled)
        return filled, kwargs

    def _recent_history_for_judge(self, group_id) -> str:
        """取最近的群聊记录（给"该不该开口"判断提供上下文）"""
        try:
            history = self._get_history(group_id)
        except Exception:
            return ""
        return (history or "")[-1500:]

    _USER_RECENT_MAX = 8

    def _note_user_text(self, group_id, user_id, text: str) -> None:
        """记下这个用户刚说的话，方便之后他发图时知道他在聊什么"""
        text = (text or "").strip()
        if not text:
            return
        key = f"{group_id}:{user_id}"
        bucket = self._user_recent.setdefault(key, [])
        bucket.append((time.time(), text[:200]))
        if len(bucket) > self._USER_RECENT_MAX:
            del bucket[:-self._USER_RECENT_MAX]

    def _recent_user_context(self, group_id, user_id, window: float = 900.0,
                             limit: int = 3) -> str:
        """取这个用户最近几句（默认 15 分钟内、最多 3 句）"""
        bucket = self._user_recent.get(f"{group_id}:{user_id}") or []
        now = time.time()
        texts = [t for ts, t in bucket if now - ts <= window and t]
        if not texts:
            return ""
        return " / ".join(texts[-limit:])

    def _stash_pending_image(self, gid: str, uid: str, name: str, images: list,
                             describe: bool = True) -> int:
        """把"只发了图、没配字"的消息先收着，返回这批一共攒了几张。

        攒着的图不会立刻触发回复；等下一条消息来了由 `_take_pending_image` 取走，
        处理时标注"这是上一条 XX 发的图"，这样同一个人连发两张、或者发完图再说一句，
        都只回一次。

        `describe=True` 时才会在后台把图描述一遍（`_describe_pending_images`）：
        描述存进 `_img_desc_cache` 并回填到聊天历史——这样积压的图不会只剩一个
        "[图片]"，模型也不会只知道第一张。**限制模式的群里默认不描述**（那里
        只认 @ / 喵喵开头 / 活跃名单 / 表情包关键词 / 复读，攒的图不该偷偷花视觉调用）。
        """
        images = [img for img in (images or []) if img is not None]
        if not images:
            return 0
        now = time.time()
        ttl = float(self.get_config("pending_image_ttl") or 120)
        max_n = max(1, int(self.get_config("pending_image_max") or 3))
        cur = self._pending_image.get(gid)
        if not isinstance(cur, dict) or now - float(cur.get("time") or 0) > ttl:
            cur = {"user_id": uid, "name": name, "images": [], "time": now}
        cur["user_id"] = uid
        cur["name"] = name or str(uid)
        cur["time"] = now
        cur["images"] = (list(cur.get("images") or []) + images)[-max_n:]
        self._pending_image[gid] = cur
        if describe:
            self._schedule_pending_describe(gid, str(cur["name"]))
        return len(cur["images"])

    def _schedule_pending_describe(self, gid: str, name: str):
        """给攒着的图起一个后台描述任务（同一个群同时只跑一个）"""
        if not bool(self.get_config("pending_image_describe", True)):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            # 没有运行中的事件循环（单测/关闭阶段）就跳过，不影响主流程
            return
        task = self._pending_desc_tasks.get(gid)
        if task is not None and not task.done():
            # 已有任务在跑：等它结束时再补一轮，别把新加的图漏掉
            item = self._pending_image.get(gid)
            if isinstance(item, dict):
                item["desc_dirty"] = True
            return
        self._pending_desc_tasks[gid] = loop.create_task(
            self._describe_pending_images(gid, name)
        )

    async def _describe_pending_images(self, gid: str, name: str = ""):
        """后台把攒着的图描述一遍，存进缓存并回填聊天历史。

        图片描述只写一句话（512px、关思考），比正经看图便宜得多；
        目的有二：① 连发多张时模型也能知道后面几张是什么
        ② 历史里不再是清一色的 "[图片]"。
        """
        item = self._pending_image.get(gid)
        if not isinstance(item, dict):
            return
        images = list(item.get("images") or [])
        if not images:
            return
        max_n = max(1, int(self.get_config("pending_image_describe_max") or 3))
        targets = images[-max_n:]
        sem = asyncio.Semaphore(2)
        owner = str(item.get("name") or name or item.get("user_id") or "")

        async def one(seg):
            key = self._img_desc_key(seg)
            if not key or key in self._img_desc_cache:
                return None
            async with sem:
                url = self._seg_field(seg, "url", "") or ""
                f = self._seg_field(seg, "file", "") or ""
                if not url and not f:
                    return None
                try:
                    desc = await self._describe_image(url, f)
                except Exception as e:
                    LOG.warning("[图片暂存] 描述失败: %s", e)
                    return None
            text = self._desc_text(desc)
            if text:
                self._img_desc_cache[key] = text
                self._trim_img_desc_cache()
            return text

        texts = [t for t in await asyncio.gather(*[one(s) for s in targets]) if t]
        if texts:
            LOG.info("[图片暂存] 群 %s 后台描述完成 %d 张：%s", gid, len(texts), "；".join(texts)[:120])
            self._patch_last_history_image(gid, owner, texts)
        # 这轮跑着的时候又攒了新图 → 补一轮（缓存命中的会直接跳过）
        cur = self._pending_image.get(gid)
        if isinstance(cur, dict) and cur.pop("desc_dirty", False):
            self._pending_desc_tasks.pop(gid, None)
            self._schedule_pending_describe(gid, str(cur.get("name") or owner))

    @staticmethod
    def _desc_text(desc: str) -> str:
        """把 "[图片:xxx]" 还原成纯描述，失败/空返回空串"""
        text = str(desc or "").strip()
        if not text or text == "[图片]":
            return ""
        if text.startswith("[图片:") and text.endswith("]"):
            text = text[len("[图片:"):-1].strip()
        return text

    def _img_desc_key(self, seg) -> str:
        """图片描述缓存的键：优先 url，其次 file"""
        url = str(self._seg_field(seg, "url", "") or "")
        if url:
            return url
        return str(self._seg_field(seg, "file", "") or "")

    def _trim_img_desc_cache(self):
        limit = 200
        while len(self._img_desc_cache) > limit:
            try:
                self._img_desc_cache.pop(next(iter(self._img_desc_cache)))
            except StopIteration:
                break

    def _patch_last_history_image(self, gid: str, name: str, texts: list):
        """把历史里最后那条 "[图片]" 补成 "[图片:描述]"

        只在这个群的历史确实以 `\\n{name}：[图片]` 结尾时才改，避免串到别人的消息上。
        """
        desc = "；".join(t for t in texts if t)
        if not desc or not name:
            return
        hist = (self.data.get("chat_history") or {}).get(str(gid))
        if not isinstance(hist, str) or not hist:
            return
        old = f"\n{name}：[图片]"
        if not hist.endswith(old):
            return
        self.data["chat_history"][str(gid)] = hist[: -len(old)] + f"\n{name}：[图片:{desc}]"

    def _pending_image_descs(self, images: list) -> list:
        """取攒着图的描述（没描述过的返回空串），与 images 一一对应"""
        out = []
        for seg in (images or []):
            key = self._img_desc_key(seg)
            out.append(self._img_desc_cache.get(key, "") if key else "")
        return out

    def _take_pending_image(self, gid: str):
        """取走这个群攒着的图（过期就丢掉）。没有则返回 None。"""
        item = self._pending_image.pop(gid, None)
        if not isinstance(item, dict):
            return None
        ttl = float(self.get_config("pending_image_ttl") or 120)
        if time.time() - float(item.get("time") or 0) > ttl:
            LOG.info("[图片暂存] 群 %s 的图超过 %.0f 秒没人接着说，丢掉", gid, ttl)
            return None
        if not item.get("images"):
            return None
        return item

    def _try_repeat(self, gid: str, uid: str, bot_id: str, text: str) -> bool:
        """两个不同的人连着发同一条纯文本 → 复读一遍。返回 True 表示已经复读。

        这里只负责记账和判断，真正发送由调用方做，方便不同入口共用。
        注意：自己发的消息、太长/太短的消息、带图消息都不参与。
        """
        if not bool(self.get_config("repeat_enabled", True)):
            return False
        if not bot_id or str(uid) == str(bot_id):
            return False
        body = (text or "").strip()
        # 空消息（纯图/纯表情）和超长消息（公告、粘贴的日志）不参与复读
        if not body or len(body) > 80:
            return False
        prev = self.last_user_msg_text.get(gid)
        if (isinstance(prev, dict) and prev.get("text") == body
                and str(prev.get("uid")) != str(uid)):
            cooldown = float(self.get_config("repeat_cooldown") or 5)
            now = time.time()
            if now - self.last_repeat_time.get(gid, 0) >= cooldown:
                self.last_repeat_time[gid] = now
                # 复读后清空记录，防止连环复读同一条
                self.last_user_msg_text[gid] = None
                return True
        self.last_user_msg_text[gid] = {"text": body, "uid": str(uid)}
        return False

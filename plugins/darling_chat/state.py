"""StateMixin：darling_chat 按职责拆分出的混入类。"""

import json
import os
import re
import time
import traceback

import msg_registry
from ncatbot.api.errors import APINotFoundError
from ncatbot.types import Reply

from .common import (
    LOG,
)
from .text_utils import (
    clean_cq_codes,
    extract_links,
)


class StateMixin:
    def _trim_histories_on_startup(self) -> None:
        """启动时把所有会话的聊天记录裁到 history_startup_trim 字（默认 1500）

        为什么这么做：网关的前缀缓存活不过一夜，第二天第一次请求必然全量重算，
        历史越长这一次越贵。启动时先把历史裁短，冷启动的那一两条请求就便宜，
        之后照常只往后追加、不影响稳态命中。
        """
        try:
            limit = int(self.get_config("history_startup_trim") or 0)
        except Exception:
            limit = 1500
        if limit <= 0:
            LOG.info("[历史] 启动裁剪已关闭（history_startup_trim=0）")
            return
        limit = max(300, limit)
        # 刚重启（比如改代码触发重载）就跳过，免得把当天还热乎的上下文切碎；
        # 只有真的隔了一段时间（默认 10 分钟以上）没说话，才算"新的一天第一次启动"。
        try:
            min_gap = int(self.get_config("history_startup_trim_min_gap") or 600)
        except Exception:
            min_gap = 600
        last_times = self.data.get("last_history_time") or {}
        if min_gap > 0 and isinstance(last_times, dict) and last_times:
            newest = max([float(v or 0) for v in last_times.values()] or [0])
            idle = time.time() - newest
            if 0 <= idle < min_gap:
                LOG.info("[历史] 距上次聊天仅 %.0f 秒（< %d 秒），像是改代码重载，跳过启动裁剪",
                         idle, min_gap)
                return
        hist = self.data.get("chat_history") or {}
        trimmed = 0
        saved = 0
        for gid in list(hist.keys()):
            text = hist.get(gid) or ""
            if len(text) <= limit:
                continue
            cut = text[-limit:]
            nl = cut.find("\n")
            if 0 < nl < 200:
                cut = cut[nl + 1:]  # 别把半句话留在开头
            cut = cut.lstrip("\n")
            saved += len(text) - len(cut)
            hist[gid] = cut
            trimmed += 1
        if trimmed:
            self._save_data()
        LOG.info("[历史] 启动裁剪：%d 个会话裁到 %d 字，共省下 %d 字", trimmed, limit, saved)

    def _activate_user_for_reminder(self, user_id: str, group_id=None):
        """闹钟提醒触发后，将被提醒的人加入1分钟活跃名单（仅群聊）

        被提醒的人在1分钟内和喵喵聊天无需@即可触发（在该提醒所属的群里）。
        私聊提醒不激活活跃名单（私聊无需活跃窗口）。
        """
        uid = str(user_id)
        if group_id is None:
            return
        gid = str(group_id)
        self.active_sessions[(gid, uid)] = time.time() + 60  # 1分钟活跃窗口
        LOG.info(f"提醒活跃: 用户 {uid} 已在群 {gid} 加入1分钟活跃名单（闹钟提醒触发）")

    def _save_data(self) -> None:
        """原子保存 data.json（覆盖框架默认实现）

        框架默认直接 json.dump 覆盖原文件：如果进程正好在写盘时被结束时
        （比如强杀/关窗口），会留下半截 JSON，下次启动读不出来就退化成 {}，
        于是解除限制模式的开关、聊天历史一起"消失"。这里改成
        写临时文件 → fsync → os.replace 原子替换，任何时刻中断都不会破坏原文件。
        """
        try:
            self.workspace.mkdir(exist_ok=True, parents=True)
            path = str(self._data_path)
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.data, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        except Exception as e:
            LOG.error("保存插件数据失败: %s", e)

    def _parse_history_msg_text(self, msg_segments: list) -> str:
        """将历史消息中的 dict 格式消息段转换为可读文本
        图片直接标记[图片]，不调用视觉模型（启动时节约token）
        """
        parts = []
        for seg in msg_segments:
            if not isinstance(seg, dict):
                continue
            seg_type = seg.get("type", "")
            if seg_type == "text":
                text = seg.get("text", "")
                if text:
                    parts.append(text)
            elif seg_type == "at":
                qq = seg.get("qq", "") or seg.get("user_id", "")
                parts.append(f"@{qq}")
            elif seg_type == "reply":
                parts.append("[回复]")
            elif seg_type == "image":
                parts.append("[图片]")
            elif seg_type == "record":
                parts.append("[语音]")
            elif seg_type == "video":
                parts.append("[视频]")
            elif seg_type == "file":
                file_name = seg.get("file_name", "") or seg.get("file", "")
                parts.append(f"[文件:{file_name}]" if file_name else "[文件]")
            elif seg_type == "face":
                parts.append("[表情]")
            elif seg_type == "forward":
                parts.append("[合并转发]")
            elif seg_type in ("json", "xml"):
                parts.append("[卡片消息]")
            elif seg_type == "node":
                parts.append("[合并转发节点]")
            else:
                if seg_type:
                    parts.append(f"[{seg_type}]")
        result = "".join(parts).strip()
        return result if result else "[非文本消息]"

    @staticmethod
    def _msg_field(obj, key: str, default=None):
        """兼容 dict / NapCatModel 两种消息对象取值（协议端实现不同，字段形态也不同）"""
        if obj is None:
            return default
        if isinstance(obj, dict):
            value = obj.get(key, default)
        else:
            value = getattr(obj, key, None)
            if value is None and hasattr(obj, "get"):
                try:
                    value = obj.get(key, default)
                except Exception:
                    value = default
            if value is None:
                value = default
        return default if value is None else value

    @staticmethod
    def _seg_field(seg, key: str, default=None):
        """兼容 dict / pydantic 消息段 取值。

        消息段里 url / file 这类字段有时是 None（比如纯 file 段没有 url），
        所以这里只在"确实取到非 None"时才返回，否则继续往下兜底。
        """
        if seg is None:
            return default
        if isinstance(seg, dict):
            value = seg.get(key, default)
            return default if value is None else value
        value = getattr(seg, key, None)
        if value is not None:
            return value
        # pydantic 段把额外字段放在 model_extra / _data 里
        for attr in ("model_extra", "_data"):
            extra = getattr(seg, attr, None)
            if isinstance(extra, dict):
                value = extra.get(key)
                if value is not None:
                    return value
        if hasattr(seg, "get"):
            try:
                value = seg.get(key, default)
            except Exception:
                value = default
            if value is not None:
                return value
        return default

    @staticmethod
    def _seg_type(seg) -> str:
        """取消息段类型（不同版本分别叫 _type / msg_seg_type / type）"""
        for attr in ("_type", "msg_seg_type", "type"):
            value = getattr(seg, attr, None)
            if isinstance(value, str) and value:
                return value
        if isinstance(seg, dict):
            return str(seg.get("type") or "")
        return ""

    @staticmethod
    def _poke_target_id(event) -> str:
        """取出"被戳的人"的 QQ 号，取不到返回空字符串。

        NcatBot 目前只把 notice_type=notify 解析成通用 NotifyEvent，
        这类事件实体上并没有 target_id 属性（target_id 是 PokeNotifyEvent
        才有的），真实字段落在 event.data 里；部分协议端还可能整段缺失。
        因此这里按 实体属性 → 数据模型 → 数据模型 extra 字典 逐层兜底。
        """
        candidates = [getattr(event, "target_id", None)]
        data = getattr(event, "data", None)
        if data is None:
            data = getattr(event, "_data", None)
        if isinstance(data, dict):
            candidates.append(data.get("target_id"))
        elif data is not None:
            candidates.append(getattr(data, "target_id", None))
            extra = getattr(data, "__pydantic_extra__", None)
            if isinstance(extra, dict):
                candidates.append(extra.get("target_id"))
        for value in candidates:
            text = str(value or "").strip()
            if text and text not in ("0", "None"):
                return text
        return ""

    def _bot_self_ids(self) -> set:
        """收集机器人自己的 QQ 号（不同版本的 NcatBot 暴露位置不同）"""
        ids = set()
        for obj in (self, getattr(self, "api", None)):
            if obj is None:
                continue
            val = getattr(obj, "self_id", None)
            if val:
                ids.add(str(val))
            qq = getattr(obj, "qq", None)
            if qq is not None:
                val = getattr(qq, "self_id", None)
                if val:
                    ids.add(str(val))
        return ids

    async def _recover_offline_messages(self):
        """启动时补录 bot 关闭期间的群聊消息到聊天历史

        遍历所有有聊天历史的群，调用 get_group_msg_history 获取最近消息，
        过滤出时间在最后记录时间之后的消息，按时间正序补录。
        图片直接标记[图片]，不调用视觉模型。

        注意：
        - 协议端返回的可能是 dict，也可能是 NapCatModel 对象，统一用 _msg_field 取值
        - last_history_time 记录的是"最后一条消息的服务端时间"，而不是处理时刻，
          否则重启后会把补录窗口整体推到现在，丢消息（原实现的 bug）
        - 协议端不支持 get_group_msg_history 时只告警一次并跳过，不刷屏报错
        """
        bot_ids = self._bot_self_ids()
        total_recovered = 0
        try:
            history_dict = self.data.get("chat_history", {}) or {}
            if not history_dict:
                LOG.info("[离线补录] 无已有聊天历史，跳过补录")
                return
            last_time_dict = self.data.get("last_history_time")
            if not isinstance(last_time_dict, dict):
                last_time_dict = {}
                self.data["last_history_time"] = last_time_dict

            for gid in list(history_dict.keys()):
                gid = str(gid)
                try:
                    last_time = float(last_time_dict.get(gid, 0) or 0)
                    if last_time <= 0:
                        continue  # 没有记录时间，无法判断哪些是离线消息

                    # 取最近 30 条群消息（协议端按倒序返回）
                    result = await self.api.qq.messaging.get_group_msg_history(gid, count=30)
                    messages = self._msg_field(result, "messages", None)
                    if not messages:
                        continue

                    offline_msgs = []
                    newest_ts = last_time
                    seen = set()
                    for msg in messages:
                        msg_time = float(self._msg_field(msg, "time", 0) or 0)
                        if msg_time > newest_ts:
                            newest_ts = msg_time
                        if msg_time <= last_time:
                            continue
                        sender = self._msg_field(msg, "sender", None)
                        sender_id = str(self._msg_field(sender, "user_id", "") or "")
                        if sender_id and sender_id in bot_ids:
                            continue  # 跳过 bot 自己的消息
                        nickname = (str(self._msg_field(sender, "card", "") or "")
                                    or str(self._msg_field(sender, "nickname", "") or "")
                                    or sender_id or "未知")
                        segments = self._msg_field(msg, "message", None) or []
                        if isinstance(segments, str):
                            content = clean_cq_codes(segments)
                        else:
                            content = self._parse_history_msg_text(list(segments))
                            if content in ("", "[非文本消息]"):
                                raw_msg = str(self._msg_field(msg, "raw_message", "") or "")
                                if raw_msg:
                                    content = clean_cq_codes(raw_msg)
                        if not content:
                            continue
                        # 同一条消息（同秒 + 同人 + 同内容）只补录一次
                        key = (sender_id, int(msg_time), content[:60])
                        if key in seen:
                            continue
                        seen.add(key)
                        offline_msgs.append((msg_time, sender_id, nickname, content))

                    if not offline_msgs:
                        # 没有新消息也把水位推进到最新一条，避免下次重复扫描
                        if newest_ts > last_time:
                            last_time_dict[gid] = newest_ts
                        continue

                    # 按时间正序补录，last_history_time 用消息时间而不是处理时刻
                    offline_msgs.sort(key=lambda x: x[0])
                    for msg_time, sender_id, nickname, content in offline_msgs:
                        self._add_to_history(gid, sender_id, nickname, content,
                                             is_bot=False, ts=msg_time)
                    last_time_dict[gid] = newest_ts
                    total_recovered += len(offline_msgs)
                    LOG.info(f"[离线补录] 群 {gid}: 补录 {len(offline_msgs)} 条离线消息")

                except Exception as e:
                    err_text = str(e)
                    if "尚未支持动作" in err_text or "[1404]" in err_text or "1404" in err_text:
                        LOG.warning("[离线补录] 协议端未实现 get_group_msg_history，本次跳过离线补录")
                        break
                    LOG.error(f"[离线补录] 群 {gid} 补录失败: {e}")
                    continue

            if total_recovered > 0:
                self._save_data()
                LOG.info(f"[离线补录] 完成，共补录 {total_recovered} 条离线消息")
            else:
                LOG.info("[离线补录] 无离线消息需要补录")

        except Exception as e:
            LOG.error(f"[离线补录] 整体失败: {e}")

    def _get_history(self, group_id: str) -> str:
        return self.data["chat_history"].get(str(group_id), "")

    def _add_to_history(self, group_id: str, user_id: str,
                         user_name: str, content: str, is_bot: bool = False,
                         ts: float = None):
        """追加一条聊天历史

        Args:
            ts: 这条消息的时间戳。补录离线消息时传服务端消息时间，
                普通聊天不传（用当前时间）。last_history_time 用它推进水位。
        """
        gid = str(group_id)
        if gid not in self.data["chat_history"]:
            self.data["chat_history"][gid] = ""
        prefix = "喵喵" if is_bot else user_name
        self.data["chat_history"][gid] += f"\n{prefix}：{content}"
        # 记录最后一条已记录消息的时间戳（用于启动时补录离线消息）
        if "last_history_time" not in self.data:
            self.data["last_history_time"] = {}
        prev = float(self.data["last_history_time"].get(gid, 0) or 0)
        self.data["last_history_time"][gid] = max(prev, float(ts)) if ts else time.time()
        # 前缀缓存友好：平时只往后追加，不动前面；涨到 history_trim_at 字才裁一次，
        # 裁完只留最后 history_keep_chars 字（裁的时候从整行边界切，别把半句留成开头）
        try:
            trim_at = max(2000, int(self.get_config("history_trim_at") or 15000))
            keep = max(300, int(self.get_config("history_keep_chars") or 3000))
        except Exception:
            trim_at, keep = 15000, 3000
        text = self.data["chat_history"][gid]
        if len(text) > trim_at:
            cut = text[-keep:]
            nl = cut.find("\n")
            if 0 < nl < 200:
                cut = cut[nl + 1:]
            self.data["chat_history"][gid] = cut.lstrip("\n")
            LOG.info("[历史] 群 %s 记录超 %d 字，裁剪到 %d 字", gid, trim_at, len(self.data["chat_history"][gid]))

    def _clear_history(self, group_id: str):
        self.data["chat_history"][str(group_id)] = ""

    async def _replace_at_with_nickname(self, raw: str, event) -> str:
        """将 raw 中的 [CQ:at,qq=123456] 替换为 @群昵称，让大模型更容易理解

        优先使用群名片(card)，其次用昵称(nickname)，获取失败则用QQ号兜底
        """
        at_uids = []
        for seg in event.message:
            seg_type = self._seg_type(seg)
            if seg_type == 'at':
                at_uid = getattr(seg, 'user_id', None) or getattr(seg, 'qq', None)
                if at_uid:
                    at_uids.append(str(at_uid))

        if not at_uids:
            return raw

        for uid in at_uids:
            nickname = uid  # 兜底用QQ号
            try:
                member_info = await self.api.qq.query.get_group_member_info(
                    event.group_id, int(uid)
                )
                # 兼容字典和对象两种返回格式
                if isinstance(member_info, dict):
                    card = member_info.get('card', '')
                    nick = member_info.get('nickname', '')
                else:
                    card = getattr(member_info, 'card', '')
                    nick = getattr(member_info, 'nickname', '')
                if card:
                    nickname = card
                elif nick:
                    nickname = nick
            except Exception:
                pass  # 获取失败，用QQ号兜底

            # 在 raw 中替换 [CQ:at,qq=123456] 为 @昵称
            raw = re.sub(rf'\[CQ:at,qq={uid}[^\]]*\]', f'@{nickname}', raw)

        return raw

    @staticmethod
    def _chat_key(event) -> str:
        """会话标识：群聊 g<群号>，私聊 p<QQ号>"""
        gid = getattr(event, "group_id", None)
        if gid:
            return "g" + str(gid)
        return "p" + str(getattr(event, "user_id", "") or "")

    def _remember_message(self, event) -> None:
        """把收到的消息记进本地缓存，供引用回复时按 message_id 还原内容"""
        try:
            mid = getattr(event, "message_id", None)
            if mid is None:
                return
            message_array = getattr(event, "message", None)
            segments = message_array.to_list() if message_array is not None else []
            now = time.time()
            key = str(mid)
            self._msg_cache[key] = {
                "message": segments,
                "raw_message": getattr(event, "raw_message", "") or "",
                "user_id": str(getattr(event, "user_id", "") or ""),
                "chat": self._chat_key(event),
                "time": now,
            }
            self._msg_cache.move_to_end(key)
            # 淘汰过旧 / 超量的条目
            while self._msg_cache:
                if (
                    len(self._msg_cache) <= self._msg_cache_max
                    and (now - next(iter(self._msg_cache.values()))["time"]) <= self._msg_cache_ttl
                ):
                    break
                self._msg_cache.popitem(last=False)
        except Exception as e:  # 缓存失败绝不影响正常聊天
            LOG.debug("缓存消息失败: %s", e)

    @staticmethod
    def _extract_quoted_parts(segments, raw_message: str = ""):
        """从消息段列表（dict 或段对象）里提取文本 / 图片信息"""
        raw_text = ""
        image_url = None
        image_file = None
        image_path = None
        for seg in segments or []:
            if isinstance(seg, dict):
                seg_type = seg.get("type", "")
                seg_data = seg.get("data") or {}
            else:
                seg_type = getattr(seg, "_type", "") or getattr(seg, "type", "")
                seg_data = seg.model_dump(exclude_none=True) if hasattr(seg, "model_dump") else {}
            if seg_type in ("text", "plaintext"):
                raw_text += seg_data.get("text", "")
            elif seg_type == "image":
                if not image_file:
                    image_url = seg_data.get("url", "")
                    image_file = seg_data.get("file", "")
                    image_path = seg_data.get("path", "")
            elif seg_type in ("json", "xml", "share"):
                # 被引用的也可能是个链接卡片：把里面的 URL 抠出来当文本
                try:
                    _blob = json.dumps(seg_data, ensure_ascii=False)
                except Exception:
                    _blob = str(seg_data)
                for _u in extract_links(_blob):
                    if _u not in raw_text:
                        raw_text += f" {_u}"

        if not raw_text and raw_message:
            raw_text = raw_message

        text_only = clean_cq_codes(raw_text) if raw_text else ""
        if image_file and not text_only:
            text_only = "[图片]"
        return (
            (text_only if text_only else "[非文本消息]"),
            (image_url or None),
            (image_file or None),
            (image_path or None),
        )

    async def _get_quoted_message(self, event):
        """获取引用消息的文本和图片信息

        返回 (text, image_url, image_file, image_path)。
        OpenQQ 没有实现 get_msg，引用段里的 id 由协议端决定：打过补丁之后它就是
        被引用消息真实的 message_id，因此只按 id 精确查「收到的缓存」和「自己发出
        的记录」，两处都没有就放弃 —— 绝不按偏移量猜，猜错比读不到更糟。
        """
        reply_segments = event.message.filter(Reply)
        if not reply_segments:
            return None, None, None, None

        reply_id = reply_segments[0].id
        if not reply_id:
            return None, None, None, None

        LOG.info("引用消息 ID: %s", reply_id)

        # 1. 本地缓存精确命中
        cached = self._msg_cache.get(str(reply_id))
        if cached:
            self._msg_cache.move_to_end(str(reply_id))
            text_result, image_url, image_file, image_path = self._extract_quoted_parts(
                cached.get("message"), cached.get("raw_message", "")
            )
            LOG.info("引用消息解析(本地缓存): text=%s, image_file=%s",
                     text_result[:50] if text_result else "None",
                     image_file or "None")
            return text_result, image_url, image_file, image_path

        # 2. 自己发出的消息（出站记录）—— id 相同才算命中
        item = msg_registry.get(str(reply_id))
        if item:
            text_result, image_url, image_file, image_path = self._extract_quoted_parts(
                item.get("message"), item.get("raw_message", "")
            )
            LOG.info("引用消息解析(出站记录): text=%s, image_file=%s",
                     text_result[:50] if text_result else "None",
                     image_file or "None")
            return text_result, image_url, image_file, image_path

        # 3. 再回退到 get_msg（NapCat 等完整实现支持）
        try:
            reply_msg = await self.api.qq.query.get_msg(message_id=reply_id)
            if not reply_msg:
                LOG.warning("get_msg 返回空")
                return None, None, None, None

            text_result, image_url, image_file, image_path = self._extract_quoted_parts(
                getattr(reply_msg, "message", None),
                getattr(reply_msg, "raw_message", "") or "",
            )
            LOG.info("引用消息解析(get_msg): text=%s, image_file=%s",
                     text_result[:50] if text_result else "None",
                     image_file or "None")
            return text_result, image_url, image_file, image_path

        except APINotFoundError:
            LOG.info("引用消息 %s 无法还原（本地缓存未命中且协议端不支持 get_msg），跳过引用内容", reply_id)
            return None, None, None, None
        except Exception as e:
            LOG.error("获取引用消息失败: %s", e)
            traceback.print_exc()
            return None, None, None, None

    async def _get_group_member_map(self, group_id) -> dict:
        """获取群成员映射 {QQ号: 昵称}，带10分钟缓存"""
        gid = str(group_id)
        now = time.time()
        cache = self._group_members_cache.get(gid)
        if cache and now - cache.get("time", 0) < 600:
            return cache["members"]
        members = {}
        try:
            result = await self.api.qq.query.get_group_member_list(gid)
            for m in result:
                qq = str(m.get("user_id", ""))
                if not qq:
                    continue
                name = m.get("card", "") or m.get("nickname", "") or qq
                members[qq] = name
        except Exception as e:
            LOG.error("获取群成员列表失败: %s", e)
            return members
        self._group_members_cache[gid] = {"time": now, "members": members}
        return members

    async def _group_name(self, group_id) -> str:
        """当前群名（带缓存；取不到就返回空串，由调用方兜底）"""
        gid = str(group_id)
        cache = getattr(self, "_group_name_cache", None)
        if not isinstance(cache, dict):
            self._group_name_cache = cache = {}
        if gid in cache:
            return cache[gid]
        name = ""
        try:
            info = await self.api.qq.query.get_group_info(gid)
            name = str(
                getattr(info, "group_name", "")
                or getattr(info, "name", "")
                or (info.get("group_name", "") if hasattr(info, "get") else "")
                or ""
            )
        except Exception as e:
            LOG.debug("[群名] 取群 %s 的名字失败：%s", gid, e)
        cache[gid] = name
        return name

    async def _get_group_members_desc(self, group_id, limit: int = 50) -> str:
        """获取群成员描述字符串 'QQ号(昵称)' 列表，供 AI 选择@谁"""
        members = await self._get_group_member_map(group_id)
        if not members:
            return ""
        lines = []
        for qq, name in list(members.items())[:limit]:
            lines.append(f"{qq}({name})")
        desc = "\n".join(lines)
        if len(members) > limit:
            desc += f"\n（群成员较多，仅展示前{limit}个，只能@列表中出现的人）"
        return desc

    def _parse_at_mentions(self, text: str, group_id) -> tuple:
        """解析 AI 回复中的 @QQ号/@昵称 标记，返回 (清洗后文本, [QQ号列表])

        把文本标记转换为真正的 at 消息段需要 QQ 号，昵称通过群成员映射反查。
        """
        gid = str(group_id)
        cache = self._group_members_cache.get(gid, {})
        qq_to_name = cache.get("members", {})
        name_to_qq = {}
        for qq, name in qq_to_name.items():
            if name and name not in name_to_qq:
                name_to_qq[name] = qq
        at_ids = []

        # 1. 解析 @QQ号（5位以上数字）
        def replace_qq(m):
            qq = m.group(1)
            if qq in qq_to_name:
                at_ids.append(qq)
                return ''
            return m.group(0)
        text = re.sub(r'@(\d{5,})', replace_qq, text)

        # 2. 解析 @昵称（按长度从长到短匹配，避免部分匹配）
        sorted_names = sorted(name_to_qq.keys(), key=len, reverse=True)
        for name in sorted_names:
            pattern = r'@' + re.escape(name) + r'(?![\w\u4e00-\u9fa5])'
            def repl(m, qq=name_to_qq[name]):
                if qq not in at_ids:
                    at_ids.append(qq)
                return ''
            text = re.sub(pattern, repl, text)

        # 去重保序
        seen = set()
        at_ids = [x for x in at_ids if not (x in seen or seen.add(x))]
        return text.strip(), at_ids

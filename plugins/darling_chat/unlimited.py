"""UnlimitedMixin：darling_chat 按职责拆分出的混入类。"""

import json
import os
import re
import time
from typing import Dict, Optional, Tuple

from .common import (
    LOG,
)

# ================================================================
# 解除限制模式 · 手动控制文件
# ================================================================
# 放在插件数据目录下（<repo>\NcatBot\data\darling_chat\unlimited_control.yaml），
# 主人可以直接用记事本改：改完保存，下一条群消息就会按新值判断（不用重启）。
_UNLIMITED_CONTROL_NAME = "unlimited_control.yaml"

_UNLIMITED_CONTROL_HEADER = """\
# ==============================================================
# 解除限制模式 · 手动控制文件
# --------------------------------------------------------------
# 怎么用：
#   1) 用记事本改下面两处，保存（Ctrl+S）即可
#   2) 不用重启 bot：下一次有群消息进来时会自动重新读这个文件
#   3) 想确认有没有生效，看 _run\\ncatbot.log 里的
#      「[解除限制] 读到控制文件：默认=...」这一行
#
# default: 没有在 groups 里单独列出的群，默认是否解除限制
#          false = 限制模式（只在被 @ / 叫「喵喵」/ 活跃期时回话）  ← 推荐
#          true  = 解除限制（所有消息都由 bot 自己判断要不要接）
#
# groups : 按群单独指定（覆盖 default）。键是群号，记得用英文引号包起来，
#          value 写 true（开）或 false（关）。
#          不知道群号？在群里发「解除限制状态」看不出群号的话，
#          看日志里 [群消息] 括号里的数字，或者启动日志的群号列表。
#
# 想一次全关：把 default 写 false，然后把 groups 里所有值都写 false。
# 想一次全开：把 default 写 true，groups 整个删掉（或都写 true）。
#
# 注意：在群里用「解除限制 / 关闭解除限制」命令开关时，
#       这个文件会被自动重写（注释会保留，格式可能被整理）。以文件为准。
# ==============================================================
"""


class UnlimitedMixin:
    # 开启/关闭的命令词：去掉"喵"、空格、波浪线后做包含匹配，并限制长度防误触
    _UNLIMITED_OFF_WORDS = (
        "关闭解除限制", "取消解除限制", "解除限制关闭", "解除限制关",
        "关闭无限制", "退出解除限制", "恢复限制",
    )

    _UNLIMITED_ON_WORDS = ("解除限制", "无限制模式")

    _UNLIMITED_STATUS_WORDS = ("解除限制状态", "解除限制查询", "无限制状态", "解除限制开了吗")

    def _unlimited_groups(self) -> Dict[str, dict]:
        groups = self.data.get("unlimited_groups")
        if not isinstance(groups, dict):
            groups = {}
            self.data["unlimited_groups"] = groups
        return groups

    def _control_file(self) -> str:
        """控制文件的绝对路径（插件数据目录下）"""
        return os.path.abspath(os.path.join(str(self.workspace), _UNLIMITED_CONTROL_NAME))

    def _unlimited_from_data(self, group_id) -> bool:
        """兜底判定：只看 data.json（控制文件缺失/读不了时用）

        1. 该群有显式 enabled 记录 → 用它；
        2. 旧格式记录（只有 since/by）→ **按关闭处理**并就地迁移；
        3. 没有任何记录 → 用配置 unlimited_mode_default。
        """
        info = self._unlimited_groups().get(str(group_id))
        if isinstance(info, dict):
            if "enabled" in info:
                return bool(info.get("enabled"))
            info["enabled"] = False
            LOG.warning("[解除限制模式] 群 %s 的记录是旧格式（没有 enabled），已按关闭处理并迁移",
                        group_id)
            try:
                self._save_data()
            except Exception as e:
                LOG.error("迁移旧格式解除限制记录失败: %s", e)
            return False
        if info is not None:
            LOG.warning("[解除限制模式] 群 %s 的记录格式异常（%r），按关闭处理", group_id, info)
            return False
        try:
            return bool(self.get_config("unlimited_mode_default"))
        except Exception:
            return False

    @staticmethod
    def _to_bool(value) -> bool:
        """把 true/false、1/0、开/关 之类都转成 bool"""
        if isinstance(value, str):
            return value.strip().lower() in ("true", "1", "yes", "y", "on", "开", "开启", "是")
        return bool(value)

    def _read_control(self) -> Optional[Tuple[bool, Dict[str, bool]]]:
        """读控制文件，返回 (default, {群号: 开关})；读不了返回 None"""
        path = self._control_file()
        try:
            with open(path, "r", encoding="utf-8") as f:
                raw = f.read()
        except FileNotFoundError:
            return None
        except Exception as e:
            LOG.warning("[解除限制] 控制文件读不了（%s），先沿用上一次的设置", e)
            return None

        doc = None
        try:
            import yaml
            doc = yaml.safe_load(raw)
        except Exception:
            try:
                doc = json.loads(raw)
            except Exception as e:
                LOG.warning("[解除限制] 控制文件格式不对，应该是 YAML（key: value）：%s", e)
                return None
        if doc is None:
            doc = {}
        if not isinstance(doc, dict):
            LOG.warning("[解除限制] 控制文件最外层应该是 default / groups 两个键")
            return None

        default = self._to_bool(doc.get("default", False))
        groups: Dict[str, bool] = {}
        raw_groups = doc.get("groups")
        if isinstance(raw_groups, dict):
            for k, v in raw_groups.items():
                gid = str(k).strip()
                if gid:
                    groups[gid] = self._to_bool(v)
        elif isinstance(raw_groups, list):
            # 也支持只列"要开的群"：groups 写成列表，列表里的都当开启
            for item in raw_groups:
                gid = str(item).strip()
                if gid:
                    groups[gid] = True
        elif raw_groups is not None:
            LOG.warning("[解除限制] groups 应该写成「群号: true/false」的形式，已忽略")
        return default, groups

    def _write_control(self, default: bool, groups: Dict[str, bool],
                       names: Optional[Dict[str, str]] = None) -> None:
        """把状态写回控制文件（原子写）"""
        path = self._control_file()
        lines = [_UNLIMITED_CONTROL_HEADER.rstrip(), "", "# ↓↓↓ 从这里往下改 ↓↓↓", "",
                 "default: %s" % ("true" if default else "false"), "", "groups:"]
        if groups:
            for gid in sorted(groups):
                line = '  "%s": %s' % (gid, "true" if groups[gid] else "false")
                name = (names or {}).get(gid)
                if name:
                    line += "   # %s" % str(name).replace("\n", " ").strip()[:24]
                lines.append(line)
        else:
            lines.append("  # 想给某个群单独开口，就照这个样子加一行：")
            lines.append('  # "100000000": true')
        text = "\n".join(lines).rstrip() + "\n"
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        self._control_cache = (bool(default), dict(groups))
        try:
            self._control_mtime = os.path.getmtime(path)
        except OSError:
            self._control_mtime = -1.0

    def _ensure_control_file(self) -> None:
        """控制文件不存在时，按当前状态生成一份（方便主人直接改）"""
        if os.path.exists(self._control_file()):
            return
        groups = {str(g): self._unlimited_from_data(g) for g in self._unlimited_groups()}
        try:
            default = bool(self.get_config("unlimited_mode_default"))
        except Exception:
            default = False
        self._write_control(default, groups)
        LOG.info("[解除限制] 已生成手动控制文件：%s（改完保存即可，不用重启）",
                 self._control_file())

    async def _annotate_control_file(self) -> None:
        """给控制文件里的每个群号补上群名注释（只为好看好找，失败就跳过）"""
        try:
            state = self._unlimited_state()
            if state is None:
                return
            default, groups = state
            raw = await self.api.qq.query.get_group_list()
            names: Dict[str, str] = {}
            for item in raw or []:
                gid = str(getattr(item, "group_id", "") or "")
                name = str(getattr(item, "group_name", "") or "")
                if gid and name:
                    names[gid] = name
            if not names:
                return
            merged = dict(groups)
            for gid in names:
                merged.setdefault(gid, bool(default))
            self._write_control(default, merged, names=names)
            LOG.info("[解除限制] 控制文件已标注 %d 个群名：%s", len(names), self._control_file())
        except Exception as e:
            LOG.debug("[解除限制] 标注群名失败（不影响开关功能）：%s", e)

    def _unlimited_state(self) -> Optional[Tuple[bool, Dict[str, bool]]]:
        """控制文件的当前内容（带 mtime 缓存，文件改了就自动重读）"""
        path = self._control_file()
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            mtime = -1.0
        cache = getattr(self, "_control_cache", None)
        if cache is not None and mtime == getattr(self, "_control_mtime", -1.0):
            return cache
        got = self._read_control()
        if got is None:
            return cache  # 读失败：沿用上一次；第一次就失败则 None（走 data 兜底）
        default, groups = got
        if cache != (default, groups):
            LOG.info("[解除限制] 读到控制文件：默认=%s，单独指定 %d 个群",
                     "解除限制" if default else "限制模式", len(groups))
        self._control_cache = (default, groups)
        self._control_mtime = mtime
        self._mirror_control_to_data(default, groups)
        return self._control_cache

    def _mirror_control_to_data(self, default: bool, groups: Dict[str, bool]) -> None:
        """把控制文件的状态同步进 data.json（群内查询用，也留个记录）"""
        mirror = self._unlimited_groups()
        changed = False
        for gid, on in groups.items():
            cur = mirror.get(gid)
            if not isinstance(cur, dict):
                cur = {"since": time.time(), "by": "control-file"}
                mirror[gid] = cur
                changed = True
            if bool(cur.get("enabled")) != bool(on):
                cur["enabled"] = bool(on)
                cur["since"] = time.time()
                cur["by"] = str(cur.get("by") or "control-file")
                changed = True
        if changed:
            try:
                self._save_data()
            except Exception as e:
                LOG.error("[解除限制] 同步控制文件到 data.json 失败：%s", e)

    def _is_unlimited(self, group_id) -> bool:
        """该群是否处于解除限制模式

        优先级：
        1. 手动控制文件 unlimited_control.yaml（主人可直接编辑，保存后下一条群消息生效）；
        2. 文件里没单独列出的群 → 用文件里的 default；
        3. 文件不存在/读不了 → 退回 data.json（旧逻辑，旧格式记录按关闭处理）。
        """
        state = self._unlimited_state()
        if state is not None:
            default, groups = state
            gid = str(group_id)
            if gid in groups:
                return bool(groups[gid])
            return bool(default)
        return self._unlimited_from_data(group_id)

    def _match_unlimited_command(self, text: str) -> Optional[bool]:
        """识别开启/关闭解除限制模式的命令

        Returns:
            True = 开启；False = 关闭；None = 不是这条命令
        """
        t = re.sub(r"[\s~～∽∼〰˜]+", "", text or "")
        t = t.replace("喵", "").lstrip("/／")
        if not t or len(t) > 14:
            return None
        if any(k in t for k in self._UNLIMITED_OFF_WORDS):
            return False
        if any(k in t for k in self._UNLIMITED_ON_WORDS):
            return True
        return None

    def _match_unlimited_status(self, text: str) -> bool:
        """识别"查询解除限制模式状态"的命令（必须比开关命令先判断）"""
        t = re.sub(r"[\s~～∽∼〰˜]+", "", text or "")
        t = t.replace("喵", "").lstrip("/／")
        if not t or len(t) > 16:
            return False
        return any(k in t for k in self._UNLIMITED_STATUS_WORDS)

    def _can_toggle_unlimited(self, event) -> bool:
        """只有主人（good_id）/ 群主 / 群管理员能开关解除限制模式"""
        uid = str(getattr(event, "user_id", "") or "")
        master = str(self.get_config("good_id") or "")
        if master and uid == master:
            return True
        try:
            role = str(getattr(event.sender, "role", "") or "")
        except Exception:
            role = ""
        return role in ("owner", "admin")

    def _set_unlimited(self, group_id, enabled: bool, by: str = "") -> None:
        """开关解除限制模式并立即落盘（重启后保留）"""
        groups = self._unlimited_groups()
        gid = str(group_id)
        # 显式记录 enabled，这样即使以后把 unlimited_mode_default 改成 True，
        # 之前手动关掉的群也不会在重启后被重新打开
        groups[gid] = {
            "enabled": bool(enabled),
            "since": time.time(),
            "by": str(by),
        }
        self._unlimited_last_reply.pop(gid, None)
        self._unlimited_pending.pop(gid, None)
        self._save_data()
        # 同步写进控制文件：让 unlimited_control.yaml 始终是"唯一真相"，
        # 主人打开文件就能看到所有群的真实状态
        state = self._unlimited_state()
        default = state[0] if state else False
        ctl_groups = dict(state[1]) if state else {}
        ctl_groups[gid] = bool(enabled)
        try:
            self._write_control(default, ctl_groups)
        except Exception as e:
            LOG.error("[解除限制] 写控制文件失败：%s", e)
        LOG.info("[解除限制模式] 群 %s %s（操作人 %s），已写入 data.json 与控制文件",
                 gid, "开启" if enabled else "关闭", by or "未知")

    @staticmethod
    def _unlimited_passive(unlimited_mode, is_at_bot, starts_with_mm,
                           starts_with_mmm, is_user_active) -> bool:
        """解除限制模式下，这条消息是否属于"被动触发"（没人点名，靠喵喵自己判断）"""
        if not unlimited_mode:
            return False
        if is_at_bot or starts_with_mm or starts_with_mmm or is_user_active:
            return False
        return True

    @classmethod
    def _unlimited_needs_judge(cls, unlimited_mode, has_image, is_at_bot,
                               starts_with_mm, starts_with_mmm, is_user_active) -> bool:
        """是否需要跑"要不要接话"的判定：被动触发、且不是纯图片消息"""
        if not cls._unlimited_passive(unlimited_mode, is_at_bot, starts_with_mm,
                                      starts_with_mmm, is_user_active):
            return False
        return not has_image

    @classmethod
    def _pending_follow_needs_judge(cls, has_pending_image, has_text,
                                    is_at_bot, starts_with_mm, starts_with_mmm) -> bool:
        """「先发图、紧接着又说话」要不要先判一下？

        以前是一律算"有图要看"，直接回复；实测这样太吵：他可能只是自己感慨一句。
        现在改成默认交给模型看情景判断，只有 @ 它 / 叫"喵喵"（明确在跟它说话）才免判。
        """
        if not has_pending_image or not has_text:
            return False
        return not (is_at_bot or starts_with_mm or starts_with_mmm)

    # 技术/排障类话题的关键词：这类对话群里往往是你一句我一句在互相排查，
    # 喵喵插话又帮不上忙，还显得在刷屏，所以提示词里会额外叮嘱它少开口
    _UNLIMITED_TECH_HINTS = (
        "404", "403", "500", "502", "503", "报错", "错误", "异常", "崩溃", "闪退",
        "日志", "堆栈", "traceback", "梯子", "代理", "机场", "订阅", "翻墙", "科学上网",
        "vpn", "clash", "v2ray", "ssr", "节点", "内核", "固件", "抓包",
        "接口", "api", "token", "密钥", "配置", "部署", "依赖", "环境变量", "编译",
        "脚本", "正则", "数据库", "服务器", "端口", "域名", "证书", "dns", "路由",
        "python", "node", "npm", "pip", "git", "docker", "json", "yaml", "http",
        "超时", "乱码", "编码", "插件", "框架",
    )

    @classmethod
    def _looks_technical(cls, text: str) -> bool:
        """粗判这条消息是不是技术/排障话题（只看关键词，不调模型）"""
        t = (text or "").lower()
        return any(k in t for k in cls._UNLIMITED_TECH_HINTS)

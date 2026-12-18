"""
猫娘表情包合成插件
支持 200+ 种表情包合成，所有文本回复均带猫娘人设"喵~"
"""

import os
import re
import sys
import time
import requests
from io import BytesIO

from ncatbot.core import registrar
from ncatbot.event.qq import GroupMessageEvent, PrivateMessageEvent
from ncatbot.plugin import NcatBotPlugin
from ncatbot.utils import get_log

_log = get_log("meme_maker")

# 修复：Python 3.14 默认禁用 user site-packages，手动添加路径
_user_site = os.path.expandvars(r'%APPDATA%\Python\Python314\site-packages')
if os.path.isdir(_user_site) and _user_site not in sys.path:
    sys.path.insert(0, _user_site)

from meme_generator import get_meme, Image as MemeImage

# 合成方法字典映射（中文到英文）
MEME_METHODS = {
    "5000兆": "5000choyen", "戒导": "abstinence", "逆转裁判气泡": "ace_attorney_dialog",
    "二次元入口": "acg_entrance", "添乱": "add_chaos", "给社会添乱": "add_chaos",
    "上瘾": "addiction", "毒瘾发作": "addiction", "一样": "alike", "支付宝支付": "alipay",
    "一直": "always", "我永远喜欢": "always_like", "防诱拐": "anti_kidnap",
    "阿尼亚喜欢": "anya_suki", "鼓掌": "applaud", "阿罗娜扔": "arona_throw",
    "升天": "ascension", "问问": "ask", "亚托莉枕头": "atri_pillow", "宁宁举牌": "ayachi_holdsign",
    "ba说": "ba_say", "继续干活": "back_to_work", "打工人": "back_to_work", "后空翻": "backflip",
    "悲报": "bad_news", "拍头": "beat_head", "揍": "beat_up", "啃": "bite",
    "真寻挨骂": "blamed_mahiro", "高血压": "blood_pressure", "蔚蓝档案标题": "batitle",
    "batitle": "batitle", "波奇手稿": "bocchi_draft", "布洛妮娅举牌": "bronya_holdsign",
    "大鸭鸭举牌": "bronya_holdsign", "奶茶": "bubble_tea", "遇到困难请拨打": "call_110",
    "咖波画": "capoo_draw", "咖波指": "capoo_point", "咖波撕": "capoo_rip", "咖波蹭": "capoo_rub",
    "咖波贴": "capoo_rub", "咖波说": "capoo_say", "咖波炖": "capoo_stew", "咖波撞": "capoo_strike",
    "咖波头槌": "capoo_strike", "舰长": "captain", "这个引起的": "caused_by_this",
    "奖状": "certificate", "证书": "certificate", "馋身子": "chanshenzi", "字符画": "charpic",
    "追列车": "chase_train", "追火车": "chase_train", "国旗": "china_flag", "智乃扔": "chino_throw",
    "智乃抛": "chino_throw", "鼠鼠搓": "clauvio_twist", "小丑": "clown", "小丑面具": "clown_mask",
    "迷惑": "confuse", "兑换券": "coupon", "捂脸": "cover_face", "爬": "crawl", "群青": "cyan",
    "白天黑夜": "daynight", "白天晚上": "daynight", "像样的亲亲": "decent_kiss", "入典": "dianzhongdian",
    "典中典": "dianzhongdian", "黑白草图": "dianzhongdian", "恐龙": "dinosaur", "小恐龙": "dinosaur",
    "注意力涣散": "distracted", "离婚协议": "divorce", "离婚申请": "divorce", "狗都不玩": "dog_dislike",
    "管人痴": "dog_of_vtb", "不要靠近": "dont_go_near", "不要按": "dont_press", "别碰": "dont_touch",
    "douyin": "douyin", "吃": "eat", "皇帝龙图": "emperor_dragon", "意若思镜": "erised_mirror",
    "灰飞烟灭": "fade_away", "狂爱": "fanatic", "狂粉": "fanatic", "闭嘴": "father_work",
    "我爸爸": "father_work", "击剑": "fencing", "我打宿傩": "fight_with_sunuo", "我打宿傩吗": "fight_with_sunuo",
    "满脑子": "fill_head", "整点薯条": "find_chips", "流萤举牌": "firefly_holdsign", "闪瞎": "flash_blind",
    "弹": "flick", "脑瓜崩": "flick", "红温": "flush", "回南天": "fogging", "水雾": "fogging",
    "关注": "follow", "芙莉莲拿": "frieren_take", "哈哈镜": "funny_mirror", "垃圾": "garbage",
    "垃圾桶": "garbage", "原神吃": "genshin_eat", "原神启动": "genshin_start", "喜报": "good_news",
    "google": "google", "谷歌验证码": "google_captcha", "猩猩扔": "gorilla_throw", "鬼畜": "guichu",
    "手枪": "gun", "锤": "hammer", "凉宫春日举": "haruhi_raise", "高低情商": "high_eq",
    "低高情商": "high_eq", "打穿": "hit_screen", "打穿屏幕": "hit_screen", "记仇": "hold_grudge",
    "抱紧": "hold_tight", "抱": "hug", "抱抱": "hug", "抱大腿": "hug_leg", "胡桃啃": "hutao_bite",
    "坐牢": "imprison", "不文明": "incivilization", "inside": "intel_inside", "采访": "interview",
    "杰瑞盯": "jerry_stare", "假面骑士": "jiamianqishi", "急急国王": "jiji_king", "汐汐": "jinhsi",
    "今汐": "jinhsi", "旧病复发": "jiubingfufa", "啾啾": "jiujiu", "跳": "jump", "万花筒": "kaleidoscope",
    "万花镜": "kaleidoscope", "凯露指": "karyl_point", "远离": "keep_away", "压岁钱不要交给": "keep_your_money",
    "踢球": "kick_ball", "卡比锤": "kirby_hammer", "卡比重锤": "kirby_hammer", "亲": "kiss", "亲亲": "kiss",
    "可莉吃": "klee_eat", "敲": "knock", "心奈印章": "kokona_seal", "泉此方看": "konata_watch",
    "偷学": "learn", "左右横跳": "left_right_jump", "让我进去": "let_me_in", "舔糖": "lick_candy",
    "舔棒棒糖": "lick_candy", "等价无穷小": "lim_x_0", "听音乐": "listen_music", "小天使": "little_angel",
    "加载中": "loading", "看扁": "look_flat", "看图标": "look_this_icon", "循环": "loop",
    "寻狗启事": "lost_dog", "永远爱你": "love_you", "洛天依要": "luotianyi_need", "天依要": "luotianyi_need",
    "洛天依说": "luotianyi_say", "天依说": "luotianyi_say", "罗永浩说": "luoyonghao_say", "鲁迅说": "luxun_say",
    "鲁迅说过": "luxun_say", "真寻看书": "mahiro_readbook", "麦克阿瑟说": "maikease", "旅行伙伴觉醒": "maimai_awaken",
    "旅行伙伴加入": "maimai_join", "交个朋友": "make_friend", "结婚申请": "marriage", "结婚登记": "marriage",
    "流星": "meteor", "米哈游": "mihoyo", "上香": "mourning", "低语": "murmur", "我朋友说": "my_friend_say",
    "我的意见如下": "my_opinion", "我的意见是": "my_opinion", "我老婆": "my_wife", "这是我老婆": "my_wife",
    "纳西妲啃": "nahida_bite", "草神啃": "nahida_bite", "亚文化取名机": "name_generator", "亚名": "name_generator",
    "需要": "need", "你可能需要": "need", "猫羽雫举牌": "nekoha_holdsign", "猫猫举牌": "nekoha_holdsign",
    "你好骚啊": "nihaosaoa", "伊地知虹夏举牌": "nijika_holdsign", "虹夏举牌": "nijika_holdsign",
    "无响应": "no_response", "诺基亚": "nokia", "有内鬼": "nokia", "不喊我": "not_call_me",
    "请假条": "note_for_leave", "我推的网友": "oshi_no_ko", "osu": "osu", "out": "out", "加班": "overtime",
    "女神异闻录5预告信": "p5letter", "P5预告信": "p5letter", "这像画吗": "paint", "小画家": "painter",
    "熊猫龙图": "panda_dragon_figure", "推锅": "pass_the_buck", "甩锅": "pass_the_buck", "拍": "pat",
    "佩佩举": "pepe_raise", "完美": "perfect", "摸": "petpet", "摸摸": "petpet", "摸头": "petpet",
    "rua": "petpet", "捏": "pinch", "捏脸": "pinch", "像素化": "pixelate", "pjsk": "pjsk",
    "世界计划": "pjsk", "普拉娜吃": "plana_eat", "普拉娜舔": "plana_eat", "顶": "head_butt", "玩": "play_together",
    "打棒球": "play_baseball", "打篮球": "play_basketball", "火柴人打篮球": "play_basketball",
    "玩游戏": "play_game", "一起玩": "play_together", "出警": "police", "警察": "policeman",
    "为什么@我": "why_at_me"
}

# 猫娘后缀
NYA = "喵~"


class MemeMakerPlugin(NcatBotPlugin):
    name = "meme_maker"
    version = "1.1.1"

    def __init__(self):
        super().__init__()
        self.headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        }
        self.data_dir = os.path.join("plugins", "meme_maker", "data")
        os.makedirs(self.data_dir, exist_ok=True)

    async def on_load(self):
        _log.info("猫娘表情包合成插件加载中喵~")
        # 检查并下载 meme 资源
        try:
            from meme_generator.resources import check_resources
            check_resources()
            _log.info("meme 资源检查完成喵~")
        except Exception as e:
            _log.warning(f"meme 资源检查失败: {e}（首次使用会自动下载）")

    @registrar.qq.on_group_message()
    async def on_group_message(self, event: GroupMessageEvent):
        await self._handle(event, nub=1)

    @registrar.qq.on_private_message()
    async def on_private_message(self, event: PrivateMessageEvent):
        await self._handle(event, nub=0)

    async def _handle(self, event, nub):
        # 优先用 event.message.text 获取纯文本（框架已解析消息段，不含@和引用）
        plain_text = getattr(event.message, 'text', None) or ''
        plain_text = plain_text.strip()

        # 兜底：从 raw_message 中清理 @、引用、CQ 码
        if not plain_text:
            import re
            raw = (getattr(event, 'raw_message', '') or '').strip()
            raw = re.sub(r'\[CQ:at,qq=\d+\]\s*', '', raw)
            raw = re.sub(r'\[CQ:reply,[^\]]*\]\s*', '', raw)
            raw = re.sub(r'\[CQ:[^\]]*\]', '', raw)
            raw = re.sub(r'@\S+\s*', '', raw)
            plain_text = raw.strip()

        # 直接匹配类型名（如"摸"、"拍"、"抱"），不再需要"表情合成:"前缀
        # 支持"关键词 + QQ 号"语法（如"猫猫举牌 10001"、"摸10001"），
        # 用指定 QQ 的头像合成；不带 QQ 号时保持原语义。
        meme_type, explicit_qq, user_text = self._parse_directive(plain_text)
        if not meme_type:
            return

        # 字典里有、但当前 meme_generator 版本已经没有的模板
        # （高低情商/警察/顶/我朋友说/不喊我），给一句提示而不是沉默。
        if get_meme(MEME_METHODS[meme_type]) is None:
            await self._reply(
                event, nub,
                f"「{meme_type}」这个表情包模板喵喵这里没有啦，换一个试试{NYA}")
            return

        # "摸摸"单独一条指令：用户想摸的是喵喵本人，所以用 bot 自己的头像合成，
        # 而不是用发送者/@的人的头像。只有"整条消息就是摸摸"时才这样判，
        # 带 @、带引用（想摸图里那个人）、显式指定了 QQ 号时保持原语义。
        pat_bot = (not explicit_qq) and self._should_use_bot_avatar(event, meme_type)

        # 优先级0: 显式 QQ 号 > 优先级1: 引用消息中的图片 >
        # 优先级2: @的头像 > 优先级3: 自己头像
        quoted_image_url, quoted_name = await self._get_quoted_image(event)
        if explicit_qq:
            # 显式点名了 QQ 号，引用图也不该抢镜头
            quoted_image_url, quoted_name = None, ""
        source_label = "quoted"
        display_name = ""

        if explicit_qq:
            qq_number = explicit_qq
            source_label = "explicit"
            avatar_path = self._download_avatar(qq_number)
            if not avatar_path:
                await self._reply(event, nub, f"这个 QQ 的头像下载失败了喵~{NYA}")
                return
        elif quoted_image_url:
            # 使用引用的图片作为素材
            qq_number = f"quoted_{event.user_id}_{int(time.time())}"
            avatar_path = self._download_image_from_url(quoted_image_url, f"quoted_{qq_number}.png")
            display_name = quoted_name
            if not avatar_path:
                await self._reply(event, nub, f"引用图片下载失败了喵~{NYA}")
                return
        else:
            if pat_bot:
                # 用 bot 自己的头像（event.self_id 就是机器人 QQ 号）
                qq_number = str(getattr(event, "self_id", "") or "")
                source_label = "bot"
                if not qq_number:
                    qq_number = str(event.user_id)
                    source_label = "avatar"
            else:
                # 提取 @ 的 QQ 号，没有则用发送者自己
                qq_number = self._extract_at_qq(event) or str(event.user_id)
                source_label = "avatar"

            try:
                int(qq_number)
            except Exception:
                await self._reply(event, nub, f"QQ 号格式不对喵~{NYA}")
                return

            # 下载头像
            # bot 头像几乎不变，命中缓存就别每次都去 qlogo 拉一遍
            avatar_path = self._download_avatar(qq_number, allow_cache=pat_bot)
            if not avatar_path:
                await self._reply(event, nub, f"头像下载失败了喵~{NYA}")
                return

        # 有些模板（比如"戒导"）会把图片的 name 画在图上当名字用，
        # 这里传用户的群名片/昵称，别再让它显示成 avatar.png
        if not display_name:
            # 引用图取不到原发送者名字时，退而用发指令这个人自己的名字
            name_qq = str(event.user_id) if quoted_image_url else qq_number
            display_name = await self._resolve_display_name(
                event, name_qq, is_bot=(pat_bot and not quoted_image_url))

        # 合成表情包（user_text 只有举牌这类纯文字模板会用上）
        result_path = self._generate_meme(
            avatar_path, meme_type, qq_number, display_name, user_text)
        if not result_path:
            await self._reply(event, nub, f"表情包合成失败了喵~{NYA}")
            return

        # 发送图片
        try:
            # OpenQQ 不支持 upload_file_stream 预上传，且 send_group_msg 要求绝对路径，
            # 所以这里直接转成绝对路径发送（相对路径会被 OpenQQ 以 1400 拒绝）
            message = [{"type": "image", "data": {"file": os.path.abspath(result_path)}}]
            if nub == 1:
                await self.api.qq.messaging.send_group_msg(str(event.group_id), message)
            else:
                await self.api.qq.messaging.send_private_msg(str(event.user_id), message)
        except Exception as e:
            _log.error(f"发送图片失败: {e}")
            await self._reply(event, nub, f"图片发送失败了喵~{NYA}")

    # 只有这几个词才被视为"想摸喵喵本人"
    _PAT_BOT_WORDS = ("摸摸",)

    _DIRECTIVE_QQ_RE = re.compile(r"^(.{1,24}?)\s*(?:qq|QQ|Qq)?\s*[:：,，]?\s*(\d{5,12})$")

    @classmethod
    def _parse_directive(cls, text):
        """把用户指令拆成 (表情名, 显式QQ号, 举牌文字)。

        支持的写法：
          - "猫猫举牌"                  → ("猫猫举牌", "", "")
          - "猫猫举牌 10001"        → ("猫猫举牌", "10001", "")
          - "摸qq123456"                → ("摸", "123456", "")
          - "猫猫举牌 生日快乐"          → ("猫猫举牌", "", "生日快乐")
        表情名必须能在 MEME_METHODS 里精确命中（取最长前缀），否则返回空。
        """
        text = (text or "").strip()
        if not text:
            return "", "", ""
        if text in MEME_METHODS:
            return text, "", ""

        head, rest, raw_rest = "", "", ""
        for length in range(min(len(text), 12), 0, -1):
            if text[:length] in MEME_METHODS:
                head, raw_rest = text[:length], text[length:]
                rest = raw_rest.strip()
                break
        if not head:
            return "", "", ""
        # 单字表情名（摸/抱/啃/锤…）容易误伤普通发言（"摸鱼"、"抱一下"），
        # 只有后面紧跟空格/冒号/qq 时才认，避免把日常聊天吃成表情指令。
        if len(head) == 1 and raw_rest and not raw_rest[0].isspace() \
                and not raw_rest.lstrip().startswith(("：", ":", ",", "，", "qq", "QQ", "Qq")):
            return "", "", ""
        rest = raw_rest.lstrip("：:,，　 ").strip()

        m = cls._DIRECTIVE_QQ_RE.match(rest) if rest else None
        if m and not m.group(1).strip():
            return head, m.group(2), ""
        qq_candidate = re.sub(r"^(?:qq)[\s:：,，]*", "", rest, flags=re.IGNORECASE).strip()
        if qq_candidate.isdigit() and 5 <= len(qq_candidate) <= 12:
            return head, qq_candidate, ""
        return head, "", rest

    def _should_use_bot_avatar(self, event, meme_type):
        """判断这条表情指令是不是"想摸喵喵本人"。

        只有整条消息就是"摸摸"（不带 @、不带引用回复、不带图片）时才返回 True，
        这样"摸摸 @某人"、"引用某人发言 + 摸摸"仍然沿用原来"摸那个人头像"的语义。
        """
        if meme_type not in self._PAT_BOT_WORDS:
            return False
        try:
            for seg in event.message:
                seg_type = getattr(seg, "_type", None) or getattr(seg, "type", None)
                seg_type = str(seg_type or "").lower()
                if seg_type in ("at", "reply", "image"):
                    return False
        except Exception:
            # 拿不到消息段时保守处理：不做 bot 头像替换
            return False
        return True

    def _extract_at_qq(self, event):
        """从消息段中提取 @ 的 QQ 号，多个 @ 时返回最后一个"""
        try:
            at_qq_list = []
            for seg in event.message:
                seg_type = getattr(seg, '_type', None) or getattr(seg, 'type', None)
                if seg_type == 'at':
                    # At 段的字段是 user_id（框架内部），OB11 协议用 qq
                    qq = getattr(seg, 'user_id', None) or getattr(seg, 'qq', None)
                    if qq:
                        at_qq_list.append(str(qq))
            if at_qq_list:
                return at_qq_list[-1]  # 返回最后一个 @
        except Exception:
            pass
        return None

    def _download_avatar(self, qq_number, allow_cache=False):
        """下载 QQ 头像。

        allow_cache=True 时，本地已有 6 小时内的头像就直接复用（bot 头像基本不变，
        每次"摸摸"都重新拉一遍会白等两三百毫秒）。
        """
        path = os.path.join(self.data_dir, f"avatar_{qq_number}.png")
        if allow_cache:
            try:
                if os.path.exists(path) and os.path.getsize(path) > 1000:
                    age = time.time() - os.path.getmtime(path)
                    if age < 6 * 3600:
                        return path
            except Exception:
                pass
        url = f"https://q.qlogo.cn/headimg_dl?dst_uin={qq_number}&spec=640"
        try:
            resp = requests.get(url, headers=self.headers, timeout=10)
            if resp.status_code == 200:
                with open(path, "wb") as f:
                    f.write(resp.content)
                return path
        except Exception as e:
            _log.error(f"头像下载失败: {e}")
        # 下载失败时，如果本地有旧头像也先顶上，别让"摸摸"直接报错
        try:
            if os.path.exists(path) and os.path.getsize(path) > 1000:
                return path
        except Exception:
            pass
        return None

    async def _get_quoted_image(self, event):
        """获取引用消息中的图片 URL 与该条消息发送者的名字。

        返回 (image_url, sender_name)，任一取不到就返回空串。
        sender_name 用于"戒导"这类把名字画在图片上的模板。
        """
        try:
            from ncatbot.types import Reply
            reply_segments = event.message.filter(Reply)
            if not reply_segments:
                return None, ""
            reply_id = reply_segments[0].id
            if not reply_id:
                return None, ""
            # 调用 get_msg 获取引用消息详情
            reply_msg = await self.api.qq.query.get_msg(message_id=reply_id)
            if not reply_msg:
                return None, ""
            # 引用消息发送者的名字（群名片优先，其次昵称）
            quoted_name = ""
            try:
                sender = reply_msg.get("sender") if isinstance(reply_msg, dict) else getattr(reply_msg, "sender", None)
                if sender:
                    if isinstance(sender, dict):
                        quoted_name = (sender.get("card") or sender.get("nickname") or "").strip()
                    else:
                        quoted_name = (getattr(sender, "card", "") or getattr(sender, "nickname", "") or "").strip()
            except Exception:
                quoted_name = ""
            # 从消息段中提取图片 URL
            message_list = reply_msg.get("message", []) if isinstance(reply_msg, dict) else getattr(reply_msg, 'message', [])
            for seg in message_list:
                if isinstance(seg, dict):
                    if seg.get("type") == "image":
                        url = seg.get("data", {}).get("url", "")
                        if url:
                            return url, quoted_name
                else:
                    seg_type = getattr(seg, '_type', None) or getattr(seg, 'type', None)
                    if seg_type == 'image':
                        url = getattr(seg, 'url', None)
                        if url:
                            return url, quoted_name
            return None, ""
        except Exception as e:
            _log.error(f"获取引用图片失败: {e}")
            return None, ""

    async def _resolve_display_name(self, event, qq_number, is_bot=False):
        """解析"图片主人"的显示名，给需要画名字的模板用。

        优先级：群名片 > QQ 昵称 > QQ 号。
        bot 自己的名字走 get_login_info（缓存），@ 别人的名字走群成员信息查询。
        """
        qq_number = str(qq_number or "")
        if not qq_number.isdigit():
            # 引用图之类的伪 QQ 号，查不到成员信息，直接用原样
            return qq_number
        sender = getattr(event, "sender", None)
        sender_id = str(getattr(sender, "user_id", "") or "") if sender else ""

        if is_bot:
            cached = getattr(self, "_bot_display_name", "")
            if cached:
                return cached
            name = ""
            try:
                info = await self.api.qq.query.get_login_info()
                name = (getattr(info, "nickname", "") or "").strip()
            except Exception as e:
                _log.warning(f"取机器人昵称失败: {e}")
            self._bot_display_name = name or "喵喵"
            return self._bot_display_name

        # 是发送者本人：直接用事件里带的名片/昵称，省一次 API
        if sender and sender_id == qq_number:
            name = (getattr(sender, "card", "") or "").strip() or (getattr(sender, "nickname", "") or "").strip()
            if name:
                return name

        # @ 了别人（或事件里没带名字）：查群成员信息
        group_id = getattr(event, "group_id", None)
        if group_id:
            try:
                member = await self.api.qq.query.get_group_member_info(
                    group_id=str(group_id), user_id=qq_number)
                name = (getattr(member, "card", "") or "").strip() or (getattr(member, "nickname", "") or "").strip()
                if name:
                    return name
            except Exception as e:
                _log.warning(f"取群成员 {qq_number} 信息失败: {e}")

        return qq_number

    def _download_image_from_url(self, image_url, save_name):
        """从 URL 下载图片到本地"""
        try:
            resp = requests.get(image_url, headers=self.headers, timeout=15)
            if resp.status_code == 200 and len(resp.content) > 100:
                path = os.path.join(self.data_dir, save_name)
                with open(path, "wb") as f:
                    f.write(resp.content)
                return path
        except Exception as e:
            _log.error(f"图片下载失败: {e}")
        return None

    def _generate_meme(self, image_path, meme_type, qq_number, display_name="", user_text=""):
        """调用 meme_generator 合成表情包

        display_name 会作为图片的 name 传进去：像"戒导"这种模板会把
        图片的 name 画在图上当作名字，不传就会显示成 avatar.png。

        以前这里写死 images=[img]、texts=[]，导致所有"纯文字举牌"
        （猫猫举牌/宁宁举牌/布洛妮娅举牌/喜报/osu…）和"要两张图"的模板
        （抱/击剑）一律 ImageNumberMismatch / TextNumberMismatch。
        现在按模板自己的 params 自适应传参。
        """
        try:
            meme_key = MEME_METHODS[meme_type]
            meme = get_meme(meme_key)
            if meme is None:
                _log.error(f"模板 {meme_key}（{meme_type}）在当前 meme_generator 版本里不存在")
                return None
            params = meme.info.params
            min_images = int(getattr(params, "min_images", 1) or 0)
            max_images = int(getattr(params, "max_images", 1) or 0)
            min_texts = int(getattr(params, "min_texts", 0) or 0)
            default_texts = [str(t) for t in (getattr(params, "default_texts", []) or [])]

            # 读取图片字节数据，创建 meme_generator.Image 对象
            img_data = b""
            if image_path and max_images > 0:
                with open(image_path, "rb") as f:
                    img_data = f.read()
            name = (display_name or "").replace("\n", " ").strip()
            if not name:
                name = str(qq_number or "")

            def _build(nm):
                # 0 张图的模板（纯文字举牌）不要塞图，否则 ImageNumberMismatch；
                # 需要多张图的模板（抱/击剑）复用同一张头像凑够下限。
                want = 0 if max_images == 0 or not img_data else max(1, min_images or 1)
                images = [MemeImage(data=img_data, name=nm[:20]) for _ in range(want)]
                # 举牌类模板的牌面文字：用户写了就用用户的，没写用模板默认
                printed = (user_text or "").strip()
                if printed and min_texts > 0:
                    texts = ([printed] + default_texts)[:min_texts]
                else:
                    texts = default_texts[:min_texts]
                while len(texts) < min_texts:
                    texts.append("")
                return meme.generate(images=images, texts=texts,
                                     options={"circle": True})

            result = _build(name)
            # 名字太长某些模板会报 TextOverLength，截短再试一次
            if type(result).__name__ == "TextOverLength" and len(name) > 6:
                _log.warning(f"名字 {name!r} 画不下，截成前 6 个字重试")
                name = name[:6]
                result = _build(name)
            # 检查是否资源缺失
            if hasattr(result, 'path') and not isinstance(result, (bytes, bytearray)):
                _log.error(f"meme 资源缺失: {result.path}")
                return None
            # result 可能是 bytes 或有 data 属性的对象
            if isinstance(result, (bytes, bytearray)):
                gif_data = result
            elif hasattr(result, 'data'):
                gif_data = result.data
            else:
                _log.error(f"meme 生成返回未知类型: {type(result)}")
                return None
            path = os.path.join(self.data_dir, f"meme_{qq_number}.gif")
            with open(path, "wb") as f:
                f.write(gif_data)
            return path
        except Exception as e:
            _log.error(f"meme 合成失败: {e}")
            return None

    async def _reply(self, event, nub, text):
        try:
            message = [{"type": "text", "data": {"text": text}}]
            if nub == 1:
                await self.api.qq.messaging.send_group_msg(str(event.group_id), message)
            else:
                await self.api.qq.messaging.send_private_msg(str(event.user_id), message)
        except Exception as e:
            _log.error(f"回复失败: {e}")

"""darling_chat 文本处理纯函数的特征测试（重构前的行为基线）。"""

from __future__ import annotations

import pytest

from plugins.darling_chat.main import (
    clean_cq_codes,
    ends_with_meow_wave,
    ensure_meow_tail,
    extract_after_think_tag,
    extract_at_user_ids,
    extract_links,
    has_reminder_intent,
    split_into_sentences,
    strip_bot_prefix,
    strip_echo_prefix,
)


class TestStripBotPrefix:
    def test_basic(self):
        assert strip_bot_prefix("喵喵：你好") == "你好"
        assert strip_bot_prefix("喵喵: 你好") == "你好"

    def test_repeated(self):
        assert strip_bot_prefix("喵喵：喵喵：你好") == "你好"

    def test_multiline_each_line(self):
        assert strip_bot_prefix("喵喵：第一行\n喵喵：第二行") == "第一行\n第二行"

    def test_content_untouched(self):
        assert strip_bot_prefix("你好喵喵：世界") == "你好喵喵：世界"

    def test_empty(self):
        assert strip_bot_prefix("") == ""
        assert strip_bot_prefix(None) == ""


class TestStripEchoPrefix:
    def test_short_tag_prefix(self):
        assert strip_echo_prefix("w：相当皇帝了", "相当皇帝了") == "相当皇帝了"

    def test_user_text_prefix(self):
        assert strip_echo_prefix("相当皇帝了：相当皇帝了", "相当皇帝了") == "相当皇帝了"

    def test_only_line_start(self):
        text = "前面说的相当皇帝了\nw：相当皇帝了"
        assert strip_echo_prefix(text, "相当皇帝了") == "前面说的相当皇帝了\n相当皇帝了"

    def test_empty_inputs(self):
        assert strip_echo_prefix("", "abc") == ""
        assert strip_echo_prefix("abc", "") == "abc"


class TestThinkTagAndCQ:
    def test_after_think_tag(self):
        assert extract_after_think_tag("思考……</think>喵喵：你好") == "你好"

    def test_no_think_tag(self):
        assert extract_after_think_tag("喵喵：直接说", "直接说") == "直接说"

    def test_clean_cq(self):
        raw = "[CQ:at,qq=123] 你好 [CQ:image,file=a.png]"
        assert clean_cq_codes(raw) == "@123 你好"


class TestExtractLinks:
    def test_basic_and_limit(self):
        raw = "看这个 https://example.com/a 还有 https://example.com/b https://example.com/c"
        assert extract_links(raw) == [
            "https://example.com/a",
            "https://example.com/b",
            "https://example.com/c",
        ]
        assert extract_links(raw, limit=2) == [
            "https://example.com/a",
            "https://example.com/b",
        ]

    def test_chinese_tail_truncated(self):
        assert extract_links("https://example.com/self-test.html里再做一遍") == [
            "https://example.com/self-test.html"
        ]

    def test_dedupe_and_image_cq_ignored(self):
        raw = (
            "[CQ:image,file=https://img.example.com/a.jpg] "
            "https://example.com/a https://example.com/a"
        )
        assert extract_links(raw) == ["https://example.com/a"]

    def test_json_card_unescape(self):
        raw = r'[CQ:json,data={"jumpUrl":"https:\/\/example.com\/a?x=1&amp;y=2"}]'
        assert extract_links(raw) == ["https://example.com/a?x=1&y=2"]

    def test_image_extension_filtered(self):
        assert extract_links("https://example.com/pic.png") == []


class TestSplitSentences:
    def test_two_sentences(self):
        assert split_into_sentences("你好喵~再见喵~") == ["你好喵~", "再见喵~"]

    def test_trailing_punctuation_kept(self):
        assert split_into_sentences("你好喵~。再见") == ["你好喵~。", "再见"]

    def test_wave_variants(self):
        assert split_into_sentences("a喵～～b") == ["a喵～～", "b"]

    def test_no_meow(self):
        assert split_into_sentences("普通一句话") == ["普通一句话"]

    def test_empty(self):
        assert split_into_sentences("") == []
        assert split_into_sentences("   ") == []


class TestEnsureMeowTail:
    @pytest.mark.parametrize(
        "text, expected",
        [
            ("你好", "你好喵~"),
            ("你好。", "你好喵~。"),
            ("你好喵", "你好喵~"),
            ("你好喵～", "你好喵~"),
            ("你好喵~喵~", "你好喵~"),
            ("喵喵喵~", "喵喵喵~"),
            ("喵！", "喵~！"),
            ("", ""),
        ],
    )
    def test_cases(self, text, expected):
        assert ensure_meow_tail(text) == expected

    def test_allow_bare_short_reply(self):
        assert ensure_meow_tail("哈哈哈", allow_bare=True) == "哈哈哈"

    def test_allow_bare_does_not_keep_meow(self):
        long_reply = "这是一段很长的普通回复没有任何喵也没有问号感叹号就是陈述句"
        assert ensure_meow_tail(long_reply, allow_bare=True) == long_reply + "喵~"

    def test_ends_with_meow_wave(self):
        assert ends_with_meow_wave("你好喵~")
        assert ends_with_meow_wave("你好喵～～")
        assert not ends_with_meow_wave("你好喵")


class TestReminderIntent:
    @pytest.mark.parametrize(
        "text, expected",
        [
            ("30分钟后提醒我喝水", True),
            ("明天8点叫我", True),
            ("每天中午12点提醒", True),
            ("每周五开黑", True),
            ("今天天气不错", False),
            ("", False),
            ("帮我记一下这个", True),
        ],
    )
    def test_cases(self, text, expected):
        assert has_reminder_intent(text) is expected


class TestExtractAtUserIds:
    @staticmethod
    def _event(segs):
        return type("E", (), {"message": segs})()

    @staticmethod
    def _seg(uid, stype="at"):
        return type("S", (), {"_type": stype, "user_id": uid})()

    def test_filters_bot_and_dedupes(self):
        ev = self._event([self._seg("111"), self._seg("999"), self._seg("111"), self._seg("222")])
        assert extract_at_user_ids(ev, bot_qq="999") == ["111", "222"]

    def test_ignores_non_at_segments(self):
        ev = self._event([self._seg("111", "text"), self._seg("222")])
        assert extract_at_user_ids(ev, bot_qq="999") == ["222"]

    def test_bad_event_returns_empty(self):
        assert extract_at_user_ids(object(), bot_qq="999") == []

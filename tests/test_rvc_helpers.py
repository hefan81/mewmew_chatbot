"""rvc_cover 纯函数特征测试。"""

from __future__ import annotations

import pytest

from plugins.rvc_cover.main import _match_command, _quoted_label, _safe_name, _song_label
from plugins.rvc_cover.music_api import (
    _name_similarity,
    _parse_duration,
    _score,
    _split_name_artist,
    clean_keyword,
    looks_like_audio_url,
    looks_like_url,
)
from plugins.rvc_cover.rvc_client import _literal_choices, _norm_type


class TestMatchCommand:
    @pytest.mark.parametrize(
        "text, expected",
        [
            ("翻唱 晴天", ("翻唱", "晴天")),
            ("翻唱《晴天》", ("翻唱", "《晴天》")),
            ("翻唱帮助", ("翻唱帮助", "")),
            ("翻唱状态", ("翻唱状态", "")),
            ("  /cover 晴天", ("cover", "晴天")),
            ("翻唱链接https://example.com/a.mp3", ("翻唱链接", "https://example.com/a.mp3")),
            ("翻唱了个啥", None),
            ("今天翻唱一首", None),
            ("", None),
            ("清唱", ("清唱", "")),
        ],
    )
    def test_cases(self, text, expected):
        assert _match_command(text) == expected


class TestLabels:
    def test_safe_name(self):
        assert _safe_name("晴天/周杰伦:test") == "晴天_周杰伦_test"
        assert _safe_name("   ") == "cover"
        assert len(_safe_name("a" * 100)) == 60

    @pytest.mark.parametrize(
        "name, seg_type, expected",
        [
            ("云原神-喵喵翻唱.mp3", "file", "云原神"),
            (r"C:\songs\晴天 - 周杰伦.wav", "file", "晴天 - 周杰伦"),
            ("", "record", "语音消息"),
            ("", "file", "群文件音频"),
        ],
    )
    def test_quoted_label(self, name, seg_type, expected):
        assert _quoted_label(name, seg_type) == expected

    def test_song_label(self):
        assert _song_label("晴天 - 周杰伦") == "晴天"
        assert _song_label("晴天－周杰伦") == "晴天"
        assert _song_label("a-b") == "a"
        assert _song_label("") == "cover"


class TestMusicHelpers:
    def test_looks_like_urls(self):
        assert looks_like_url("https://example.com")
        assert not looks_like_url("example.com")
        assert looks_like_audio_url("https://example.com/a.mp3?token=1")
        assert not looks_like_audio_url("https://example.com/a.jpg")
        assert not looks_like_audio_url("a.mp3")

    @pytest.mark.parametrize(
        "text, expected",
        [
            ("帮我翻唱一首《晴天》吧喵~", "晴天"),
            ("翻唱 晴天 周杰伦", "晴天 周杰伦"),
            ("cover 晴天", "晴天"),
            ("《起风了》", "起风了"),
            ("", ""),
        ],
    )
    def test_clean_keyword(self, text, expected):
        assert clean_keyword(text) == expected

    @pytest.mark.parametrize(
        "keyword, expected",
        [
            ("晴天 周杰伦", ("晴天", "周杰伦")),
            ("晴天-周杰伦", ("晴天", "周杰伦")),
            ("晴天（原唱：周杰伦）", ("晴天", "周杰伦")),
            ("晴天", ("晴天", "")),
            ("晴天 周杰伦 经典", ("晴天", "周杰伦 经典")),
        ],
    )
    def test_split_name_artist(self, keyword, expected):
        assert _split_name_artist(keyword) == expected

    def test_name_similarity(self):
        assert _name_similarity("晴天", "晴天 (Live)") == 1.0
        assert _name_similarity("晴天", "晴天娃娃") == 0.9
        assert _name_similarity("x", "xyz") == 0.3
        assert _name_similarity("", "晴天") == 0.0

    def test_score(self):
        base = {"name": "晴天", "artist": "周杰伦", "album": "叶惠美"}
        assert _score(base, "晴天", "周杰伦") == 8
        assert _score(base, "稻香", "周杰伦") == 2
        assert _score(base, "晴天", "林俊杰") == 3
        assert _score({"name": "晴天 (翻唱)", "artist": "", "album": ""}, "晴天", "") == -1
        assert _score({"name": "[Free] 晴天", "artist": "", "album": ""}, "晴天", "") == 0
        assert _score({"name": "[Free] 伴奏", "artist": "", "album": ""}, "晴天", "") == -10

    def test_parse_duration(self):
        assert _parse_duration("03:45") == 225
        assert _parse_duration("1:02:03") == 3723
        assert _parse_duration("75") == 0
        assert _parse_duration("") == 0
        assert _parse_duration("abc") == 0


class TestRvcClientHelpers:
    def test_norm_type(self):
        assert _norm_type({"type": "str"}) == "str"
        assert _norm_type("int") == "int"
        assert _norm_type(None) == ""

    def test_literal_choices(self):
        assert _literal_choices("Literal['a', \"b\"]") == ["a", "b"]
        assert _literal_choices("Literal[]") == []
        assert _literal_choices("str") == []

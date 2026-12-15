"""相談（/相談）の文字の無害化・相談番号・仮名・issue の文面。"""

import re

from domain import consult


def test_clean_drops_invisible_and_direction_override_characters():
    text = (
        "ab"
        + chr(0x200B)
        + "c"
        + chr(0x202E)
        + "evil"
        + chr(0x2066)
        + "x"
        + chr(0x2069)
        + chr(0xFEFF)
        + "\x00\x07"
        + chr(0xE000)
        + "ok"
    )
    assert consult.clean(text, 100, multiline=False) == "abcevilxok"


def test_clean_keeps_japanese_and_emoji_and_normalizes_to_nfc():
    # 「か」+ 結合用の濁点（U+3099）は、NFC で「が」1 文字になる
    assert consult.clean("か" + chr(0x3099) + "ちゃ🎰ペリカ", 100, multiline=False) == "がちゃ🎰ペリカ"


def test_clean_caps_stacked_combining_marks():
    acute = chr(0x301)  # 結合用の鋭アクセント。x とは NFC で合成されない
    zalgo = "x" + acute * 30 + "b"
    assert consult.clean(zalgo, 100, multiline=False) == "x" + acute * 2 + "b"


def test_clean_line_handling():
    text = "一行目\r\n\r\n\r\n\r\n二行目" + chr(0x2028) + "三行目\t終わり   \n"
    assert consult.clean(text, 100, multiline=True) == "一行目\n\n二行目\n三行目 終わり"
    assert consult.clean(text, 100, multiline=False) == "一行目    二行目 三行目 終わり"
    many = "\n".join(str(i) for i in range(100))
    assert consult.clean(many, 10_000, multiline=True).count("\n") == consult.BODY_MAX_LINES - 1


def test_clean_truncates_and_empty_stays_empty():
    assert consult.clean("あ" * 100, 10, multiline=False) == "あ" * 10
    assert consult.clean(chr(0x200B) * 2 + "  \n\n", 10, multiline=True) == ""


def test_issue_body_fences_user_text_longer_than_any_backtick_run():
    body = "````\n@everyone <script>alert(1)</script> #1 [x](http://evil)\n```"
    out = consult.issue_body(42, "bug", "abc123", "題 ```` 名", body)
    fence = re.search(r"^(`+)text$", out, re.M)
    assert fence is not None and len(fence.group(1)) == 5
    inside = out.split(fence.group(0) + "\n", 1)[1]
    assert inside.endswith("\n" + fence.group(1) + "\n")  # 閉じのフェンスは最後の行だけ
    assert body in inside and "`abc123`" in out and "S-0042" in out


def test_issue_title_neutralizes_mentions_and_refs():
    title = consult.issue_title(7, "request", "@everyone #12 直して")
    assert title == "[相談 S-0007] 要望: ＠everyone ＃12 直して"
    assert "@" not in title


def test_ticket_code_and_parse():
    assert consult.ticket_code(42) == "S-0042"
    assert consult.ticket_code(12345) == "S-12345"
    for text in ("S-0042", "s42", " 42 ", "S-42"):
        assert consult.parse_ticket(text) == 42
    for text in ("", "S-", "0", "abc", "42; DROP TABLE"):
        assert consult.parse_ticket(text) is None


def test_pseudonym_is_stable_per_user_and_depends_on_secret():
    a = consult.pseudonym("secret", 1, 100)
    assert a == consult.pseudonym("secret", 1, 100)
    assert re.fullmatch(r"[0-9a-f]{6}", a)
    assert a != consult.pseudonym("secret", 1, 101)
    assert a != consult.pseudonym("other", 1, 100)


def test_daily_max_is_ten():
    assert consult.DAILY_MAX == 10

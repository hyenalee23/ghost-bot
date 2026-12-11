import pytest

from register import (ALT_NICK_FORMAT, FRIEND_NICK_FORMAT, build_member, build_simple,
                      parse_tier)

RIOT = "Hide on bush#KR1"


@pytest.mark.parametrize("tier, main, sub, expected", [
    ("d", "mid", "top", "D MID/TOP"),
    ("다이아2", "미드", "", "D MID"),
    ("플레1", "sup", "ad", "P SUP/AD"),
    ("M 250", "jg", "", "M2 JG"),
    ("마스터 100점", "TOP", "-", "M1 TOP"),
    ("M101", "MID", "", "M1 MID"),
    ("M0", "AD", "", "M1 AD"),
    ("M 700", "AD", "", "M7 AD"),
    ("M 750", "AD", "", "M7 AD"),
    ("M 799", "AD", "", "M7 AD"),
    ("M 800", "AD", "", "M8 AD"),
    ("M 199", "AD", "", "M1 AD"),
    ("M 200", "AD", "", "M2 AD"),
    ("M3", "AD", "", "M1 AD"),
    ("그마", "jg", "sup", "GM JG/SUP"),
    ("P", "ALL", "TOP", "P ALL"),
    ("G", "AD", "AD", "G AD"),
    ("골드 4", "원딜", "서폿", "G AD/SUP"),
    ("챌1", "정글", "", "C JG"),
    ("마스터 1250 LP", "bot", "", "M12 AD"),
])
def test_spec_cases(tier, main, sub, expected):
    reg = build_member(RIOT, tier, main, sub)
    assert reg.errors == []
    assert reg.nickname == f"{RIOT} {expected}"


@pytest.mark.parametrize("tier, main, sub, message", [
    ("M", "MID", "", "마스터는 점수(LP)까지"),
    ("S", "MID", "ALL", "ALL은 주라인에만"),
    ("S", "", "TOP", "주라인을 적어주세요"),
    ("다이아몬드요", "MID", "", "티어를 알 수 없어요"),
    ("S", "원딜러", "", "주라인을 알 수 없어요"),
])
def test_errors(tier, main, sub, message):
    reg = build_member(RIOT, tier, main, sub)
    assert reg.nickname is None
    assert any(message in e for e in reg.errors)


def test_all_errors_collected_at_once():
    reg = build_member("닉네임만", "M", "", "ALL")
    assert len(reg.errors) == 4  # 닉네임, 마스터 점수, 주라인, 부라인 ALL


def test_riot_id_spacing_normalized():
    assert build_member("  Hide  on bush # KR1 ", "d", "mid").nickname == "Hide on bush#KR1 D MID"


def test_too_long_nickname():
    reg = build_member("가나다라마바사아자차카타파하가나다라#KR1", "M 999", "MID", "TOP")
    assert reg.nickname is None and "32자" in reg.errors[0]


def test_friend_and_alt():
    assert build_simple("Hide on bush", FRIEND_NICK_FORMAT).nickname == "Hide on bush 지인"
    assert build_simple(" Hide  on bush ", ALT_NICK_FORMAT).nickname == "Hide on bush 부계정"
    assert build_simple("Hide on bush#KR1", ALT_NICK_FORMAT).nickname == "Hide on bush 부계정"  # 태그는 뗌
    assert build_simple("  ", ALT_NICK_FORMAT).errors


def test_tier_aliases():
    for text, code in [("diamond", "D"), ("plat", "P"), ("에메", "E"), ("master 50", "M1"),
                       ("GM", "GM"), ("iron4", "I"), ("Bronze 2", "B"), ("실버", "S")]:
        assert parse_tier(text) == code


def test_find_member_by_name():
    from types import SimpleNamespace as N
    from register import find_member_by_name
    members = [N(id=1, bot=False, display_name="Hide on bush 부계정"),
               N(id=2, bot=False, display_name="Hide on bushes#KR1 D MID"),
               N(id=3, bot=False, display_name="Hide on bush#KR1 D MID/TOP")]
    guild = N(members=members)
    assert find_member_by_name(guild, "hide on bush", exclude_id=9).id == 3
    assert find_member_by_name(guild, "없는닉", exclude_id=9) is None

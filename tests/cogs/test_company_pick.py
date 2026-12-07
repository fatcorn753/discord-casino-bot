"""/会社 の会社選び: autocomplete の値の読み取りと候補。"""

from types import SimpleNamespace

import pytest

from cogs.company.pick import CHOICE_LIMIT, company_choices, owner_name, parse_owner_id
from domain.ports.contracts import CompanyListRow
from tests.fakes import as_guild


@pytest.mark.parametrize(
    ("raw", "want"),
    [
        ("123456789012345678", 123456789012345678),
        (" 42 ", 42),
        ("", None),
        ("abc", None),
        ("12a", None),
        ("-5", None),
        ("１２３", None),  # 全角は autocomplete の値ではない
        ("0", None),
        ("9" * 25, None),  # 桁あふれ
        ("9223372036854775808", None),  # 2**63
    ],
)
def test_parse_owner_id(raw, want):
    assert parse_owner_id(raw) == want


def _row(owner_id: int, name: str, bond: int = 0) -> CompanyListRow:
    return {
        "owner_id": owner_id,
        "name": name,
        "kind": "mine",
        "level": 1,
        "dividend_rate": 0.0,
        "stakes_total": 0,
        "bond_remaining": bond,
    }


def _guild(members):
    return as_guild(
        SimpleNamespace(get_member=lambda i: SimpleNamespace(display_name=members[i]) if i in members else None)
    )


def test_choices_show_company_and_owner_name_with_owner_id_as_value():
    guild = _guild({1: "たろう"})
    out = company_choices([_row(1, "帝愛商事"), _row(2, "抜けた人の会社")], guild, "")
    assert [(c.name, c.value) for c in out] == [("帝愛商事（たろう）", "1"), ("抜けた人の会社（2）", "2")]
    assert owner_name(None, 7) == "7"


def test_choices_filter_by_company_or_owner_name_and_cap_at_25():
    guild = _guild({1: "たろう", 2: "はなこ"})
    rows = [_row(1, "帝愛商事"), _row(2, "ABC")]
    assert [c.value for c in company_choices(rows, guild, "帝")] == ["1"]
    assert [c.value for c in company_choices(rows, guild, "はな")] == ["2"]
    assert [c.value for c in company_choices(rows, guild, "abc")] == ["2"]  # 大文字小文字は区別しない
    assert company_choices(rows, guild, "ない") == []
    many = [_row(i, f"会社{i}") for i in range(1, 40)]
    assert len(company_choices(many, guild, "")) == CHOICE_LIMIT


def test_choices_put_companies_with_an_open_bond_offer_first():
    guild = _guild({})
    rows = [_row(1, "A"), _row(2, "B", bond=1_000), _row(3, "C"), _row(4, "D", bond=5)]
    assert [c.value for c in company_choices(rows, guild, "")] == ["2", "4", "1", "3"]

import pytest

from assay import env_rules
from assay.errors import Invalid


def r(id, when="before", **kw):
    return {"id": id, "when": when, "do": kw.pop("do", f"do {id}"), **kw}


@pytest.mark.parametrize("rule", [
    r("Bad Id"),
    r("x", when="after"),
    r("x", do="  "),
    r("x", when="while", undo="nope"),
    r("x", **{"for": {"roles": ["Admin"]}}),
    r("x", ci="manual"),
    r("x", when="while", ci="auto"),
    r("x", **{"for": {"kinds": ["deploy"]}}),
    r("x", **{"for": {"colour": ["red"]}}),
])
def test_validate_rejects_bad_fields(rule):
    with pytest.raises(Invalid):
        env_rules.validate(rule)


def test_validate_normalises_missing_scope():
    assert env_rules.validate(r("reserve", undo="release"))["for"] == {}


def test_personal_cannot_reuse_team_id():
    with pytest.raises(Invalid) as e:
        env_rules.merge([r("reserve")], [r("reserve")])
    assert e.value.code == "rule_id_taken"


def test_merge_marks_levels():
    merged = env_rules.merge([r("reserve")], [r("vpn")])
    assert {(x["id"], x["level"]) for x in merged} == {("reserve", "team"), ("vpn", "personal")}


def test_before_order_personal_first():
    merged = env_rules.merge([r("reserve"), r("window", when="while")], [r("vpn"), r("vm")])
    assert [x["id"] for x in env_rules.before_order(merged)] == ["vpn", "vm", "reserve"]
    assert [x["id"] for x in env_rules.while_rules(merged)] == ["window"]


def test_undo_reverses_done_order():
    merged = env_rules.merge([r("reserve", undo="release")], [r("vpn"), r("vm", undo="shut down")])
    assert [x["id"] for x in env_rules.undo_order(["vpn", "vm", "reserve"], merged)] == ["reserve", "vm"]


def test_scope_areas_any_match_and_unscoped_only_without_areas():
    billing, plain = r("reset", **{"for": {"areas": ["billing"]}}), r("reserve")
    rules = env_rules.merge([billing, plain], [])
    assert [x["id"] for x in env_rules.applicable(rules, "run", ["auth", "billing"])] == ["reset", "reserve"]
    assert [x["id"] for x in env_rules.applicable(rules, "run", [])] == ["reserve"]


def test_scope_kind():
    rules = env_rules.merge([r("reset", **{"for": {"kinds": ["run"]}})], [])
    assert env_rules.applicable(rules, "run")
    assert not env_rules.applicable(rules, "trial")
    assert not env_rules.applicable(rules, "explore")
    assert env_rules.applicable(rules, None)  # listing keeps every rule


def test_scope_roles_on_while_rules():
    rules = env_rules.merge([r("no-admin", when="while", **{"for": {"roles": ["Admin"]}})], [])
    assert env_rules.applicable(rules, "run", roles=["Admin", "Editor"])
    assert not env_rules.applicable(rules, "run", roles=["Editor"])


@pytest.mark.parametrize("team", [["reserve"], "reserve", [r("x"), r("x")]])
def test_malformed_rules_are_invalid_not_a_crash(team):
    with pytest.raises(Invalid):
        env_rules.merge(team, [])

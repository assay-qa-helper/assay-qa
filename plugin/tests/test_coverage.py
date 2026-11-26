import pytest

from assay.errors import Invalid
from assay.models import Citation, Step

CONTROLS = [
    {"name": "Delivery option", "kind": "choice", "options": ["Standard", "Express", "Scheduled"],
     "effects": "fee and delivery time change"},
    {"name": "Drop-off", "kind": "choice", "options": ["Leave at the door", "Hand it to me"]},
    {"name": "Address", "kind": "editable_section"},
    {"name": "Seller", "kind": "switch"},
]


@pytest.fixture
def area(svc):
    svc.create_project("DEMO", "Demo", {})
    a = svc.propose_area("DEMO", "Checkout")
    src = svc.add_source("DEMO", "observation", "Checkout", "Checkout page with delivery options", "https://app.local/checkout")
    svc.propose_knowledge("DEMO", "page", "Checkout", "b", [Citation(src.id, "Checkout page")], area=a.key,
                          structured={"how_to_reach": "Cart › Checkout", "controls": CONTROLS})
    return a


def test_page_controls_are_validated(svc, area):
    src = svc.add_source("DEMO", "observation", "x", "Checkout page", "https://app.local/x")
    with pytest.raises(Invalid, match="controls"):
        svc.propose_knowledge("DEMO", "page", "P", "b", [Citation(src.id, "Checkout page")],
                              structured={"controls": [{"kind": "choice"}]})
    with pytest.raises(Invalid, match="kind"):
        svc.propose_knowledge("DEMO", "page", "P", "b", [Citation(src.id, "Checkout page")],
                              structured={"controls": [{"name": "X", "kind": "sparkle"}]})


def test_coverage_lists_every_option_and_what_tests_mention_it(svc, area):
    svc.draft_test("DEMO", "Standard delivery shows its fee", "",
                   [Step("Choose Standard delivery", "Fee shows", "observed")], area_ref=area.key)
    svc.draft_test("DEMO", "Express delivery", "", [Step("Choose express", "Fee is higher", "observed")], area_ref=area.key)
    svc.draft_test("DEMO", "Edit the address", "", [Step("Edit the Address", "New address shown", "observed")],
                   area_ref=area.key)
    cov = svc.coverage_area(area.key)
    rows = {(r["control"], r["option"]): r["tests"] for r in cov["rows"]}
    assert rows[("Delivery option", "Standard")] == ["DEMO-T1"]
    assert rows[("Delivery option", "Express")] == ["DEMO-T2"]
    assert rows[("Address", None)] == ["DEMO-T3"]
    uncovered = {(r["control"], r["option"]) for r in cov["uncovered"]}
    assert uncovered == {("Delivery option", "Scheduled"), ("Drop-off", "Leave at the door"),
                         ("Drop-off", "Hand it to me"), ("Seller", None)}


def test_coverage_cli(svc, area, run_cli):
    out = run_cli("coverage", "area", area.key)
    assert len(out["uncovered"]) == 7 and out["rows"][0]["page"] == "Checkout"

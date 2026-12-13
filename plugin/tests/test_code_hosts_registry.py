import pytest

from assay import code_hosts
from assay.errors import Invalid
from assay.code_hosts import HostType, PrRef, parse_pr_ref, register, unregister


def test_registry_contains_github_and_azure():
    assert {"github", "azure"} <= set(code_hosts.names())


def test_bang_reference_needs_a_bang_default_host():
    with pytest.raises(Invalid, match="not a pull request reference"):
        parse_pr_ref("acme/web!42")


@pytest.mark.skip(reason="superseded by test_code_host_gitlab (GitLab plan)")
def test_unknown_host_is_invalid_and_lists_the_known_ones():
    with pytest.raises(Invalid, match=r"unknown code host 'gitlab' \(known: .*azure.*github|known: .*github.*azure"):
        code_hosts.get("gitlab")


def test_registry_adds_and_removes_a_fake_host():
    before = code_hosts.names()
    register(HostType("fakelab", "FakeLab", "!", ("FAKELAB_TOKEN",), make=lambda **kw: None,
                      parse_url=lambda text: None))
    try:
        assert code_hosts.names() == before + ["fakelab"]
        assert parse_pr_ref("acme/web!42", default_host="fakelab") == PrRef("fakelab", "acme/web", 42)
    finally:
        unregister("fakelab")
    assert code_hosts.names() == before

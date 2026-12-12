import base64

import httpx
import pytest

from assay.errors import NotFound, Unavailable
from assay.vendors.azure import API_VERSIONS, AzureAPI, is_services, org_url

TOKEN = "azpat_supersecret123"
BASE = "https://dev.azure.com/acme"


def api_with(handler, bearer=False):
    return AzureAPI(BASE, TOKEN, bearer=bearer, transport=httpx.MockTransport(handler))


def test_org_url_forms():
    assert org_url("https://dev.azure.com/acme/Proj/_workitems/edit/1") == "https://dev.azure.com/acme"
    assert org_url("https://dev.azure.com/acme/") == "https://dev.azure.com/acme"
    assert org_url("https://acme.visualstudio.com/Proj/_git/r") == "https://acme.visualstudio.com"
    assert org_url("https://acme.visualstudio.com") == "https://acme.visualstudio.com"
    assert org_url("https://tfs.corp/tfs/DefaultCollection/Proj/_git/r") == "https://tfs.corp/tfs/DefaultCollection"
    assert org_url("https://tfs.corp/DefaultCollection") == "https://tfs.corp/DefaultCollection"


ORG_URL_CASES = [
    ("https://dev.azure.com/acme/Proj/_workitems/edit/1", "https://dev.azure.com/acme"),
    ("https://dev.azure.com/acme/", "https://dev.azure.com/acme"),
    ("https://acme.visualstudio.com/Proj/_git/r", "https://acme.visualstudio.com"),
    ("https://acme.visualstudio.com", "https://acme.visualstudio.com"),
    # Server: without a `_` segment the whole path is the collection URL (System.CollectionUri).
    ("https://tfs.corp/tfs/DefaultCollection/", "https://tfs.corp/tfs/DefaultCollection"),
    ("https://tfs.corp/tfs/DefaultCollection", "https://tfs.corp/tfs/DefaultCollection"),
    ("https://tfs.corp/DefaultCollection", "https://tfs.corp/DefaultCollection"),
    # With a `_` segment the area and the project before it are cut.
    ("https://tfs.corp/tfs/DefaultCollection/Proj/_workitems/edit/1", "https://tfs.corp/tfs/DefaultCollection"),
    ("https://tfs.corp/DefaultCollection/Proj/_git/r/pullrequest/3", "https://tfs.corp/DefaultCollection"),
    ("https://tfs.corp/DefaultCollection/_git/r", "https://tfs.corp/DefaultCollection"),
]


@pytest.mark.parametrize("url,expected", ORG_URL_CASES)
def test_org_url_cases_and_idempotent(url, expected):
    assert org_url(url) == expected
    assert org_url(org_url(url)) == org_url(url)


def test_is_services():
    assert is_services("https://dev.azure.com/acme")
    assert is_services("https://acme.visualstudio.com/Proj")
    assert not is_services("https://tfs.corp/tfs/DefaultCollection")


def test_api_versions_table():
    assert API_VERSIONS == {"default": "7.0", "comments": "7.0-preview.3", "properties": "7.0-preview.1",
                            "connection": "7.0-preview"}


def test_pat_is_basic_with_empty_user_and_bearer_for_pipelines():
    seen = []

    def handler(request: httpx.Request):
        seen.append(request.headers["Authorization"])
        return httpx.Response(200, json={})

    api_with(handler).get("_apis/projects")
    api_with(handler, bearer=True).get("_apis/projects")
    assert seen[0] == "Basic " + base64.b64encode(f":{TOKEN}".encode()).decode()
    assert seen[1] == f"Bearer {TOKEN}"


def test_api_version_default_and_preview_pin():
    urls = []

    def handler(request: httpx.Request):
        urls.append(request.url)
        return httpx.Response(200, json={"ok": 1})

    api = api_with(handler)
    assert api.get("_apis/x", top=5) == {"ok": 1}
    api.get("_apis/x", api="comments")
    assert urls[0].params["api-version"] == "7.0" and urls[0].params["top"] == "5"
    assert urls[0].path == "/acme/_apis/x"
    assert urls[1].params["api-version"] == "7.0-preview.3"


def test_paged_follows_continuation_token():
    calls = []

    def handler(request: httpx.Request):
        calls.append(request.url.params.get("continuationToken"))
        if calls[-1] is None:
            return httpx.Response(200, json={"value": [{"id": 1}, {"id": 2}]},
                                  headers={"x-ms-continuationtoken": "tok2"})
        return httpx.Response(200, json={"value": [{"id": 3}]})

    assert [i["id"] for i in api_with(handler).paged("_apis/projects")] == [1, 2, 3]
    assert calls == [None, "tok2"]


def test_not_found():
    api = api_with(lambda r: httpx.Response(404))
    with pytest.raises(NotFound):
        api.get("_apis/projects/zzz")


def test_allow_returns_the_response():
    api = api_with(lambda r: httpx.Response(404))
    assert api._send("GET", "_apis/x", allow=(404,)).status_code == 404


def test_refusal_names_the_permission_hint():
    api = api_with(lambda r: httpx.Response(403))
    with pytest.raises(Unavailable) as e:
        api.get("_apis/x", need="Work Items (Read)")
    assert "(403)" in str(e.value) and "Work Items (Read)" in str(e.value)
    with pytest.raises(Unavailable) as e:
        api.get("_apis/x")
    assert "check the token's scopes" in str(e.value)


def test_errors_never_echo_the_token():
    for status in (401, 403, 500):
        api = api_with(lambda r, s=status: httpx.Response(s))
        with pytest.raises(Unavailable) as e:
            api.get("_apis/projects")
        assert TOKEN not in str(e.value) and "Authorization" not in str(e.value)
        assert str(status) in str(e.value)


def test_sign_in_page_and_redirect_are_refusals():
    cases = [httpx.Response(203, text="<html>Sign in</html>", headers={"content-type": "text/html"}),
             httpx.Response(302, headers={"location": "https://spsprodweu.vssps.visualstudio.com/_signin"}),
             httpx.Response(200, text="<html>Sign in</html>", headers={"content-type": "text/html"})]
    for resp in cases:
        api = api_with(lambda r, resp=resp: resp)
        with pytest.raises(Unavailable) as e:
            api.get("_apis/projects", need="Project (Read)")
        assert "Project (Read)" in str(e.value) and TOKEN not in str(e.value)
        with pytest.raises(Unavailable):
            list(api.paged("_apis/projects"))


def test_bearer_auth_on_paged():
    seen = []

    def handler(request: httpx.Request):
        seen.append(request.headers["Authorization"])
        return httpx.Response(200, json={"value": [{"id": 1}]})

    assert list(api_with(handler, bearer=True).paged("_apis/x")) == [{"id": 1}]
    assert seen == [f"Bearer {TOKEN}"]


def test_401_names_the_need_text():
    api = api_with(lambda r: httpx.Response(401))
    with pytest.raises(Unavailable) as e:
        api.get("_apis/x", need="Code (Read)")
    assert "(401)" in str(e.value) and "Code (Read)" in str(e.value)


def test_unreachable_never_echoes_the_token():
    def handler(request):
        raise httpx.ConnectError("boom", request=request)

    with pytest.raises(Unavailable) as e:
        api_with(handler).get("_apis/projects")
    assert TOKEN not in str(e.value)

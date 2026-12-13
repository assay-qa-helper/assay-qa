import httpx
import pytest

from assay.errors import NotFound, Unavailable
from assay.vendors.gitlab import GitLabAPI, instance_url, project_id

TOKEN = "glpat-supersecret123"
BASE = "https://gl.corp/gitlab/"


def api_with(handler):
    return GitLabAPI(BASE, TOKEN, transport=httpx.MockTransport(handler))


def test_instance_url_forms():
    assert instance_url(None) == "https://gitlab.com"
    assert instance_url("") == "https://gitlab.com"
    assert instance_url("https://gl.corp/gitlab/") == "https://gl.corp/gitlab"


def test_project_id_encodes_the_path_once():
    assert project_id("acme/sub/notes") == "acme%2Fsub%2Fnotes" == project_id("acme%2Fsub%2Fnotes")


def test_private_token_header_and_api_root():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json=[])

    api_with(handler).get("projects", search="x")
    assert str(seen[0].url).startswith("https://gl.corp/gitlab/api/v4/projects")
    assert seen[0].url.params["search"] == "x"
    assert seen[0].headers["PRIVATE-TOKEN"] == TOKEN


def test_encoded_project_path_survives_in_the_url():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={})

    api_with(handler).get(f"projects/{project_id('acme/sub/notes')}/issues")
    assert "/projects/acme%2Fsub%2Fnotes/issues" in str(seen[0].url)


def test_paged_follows_x_next_page():
    pages = {"1": ([{"i": 1}, {"i": 2}], "2"), "2": ([{"i": 3}], "")}
    seen = []

    def handler(request):
        seen.append(request.url.params)
        items, nxt = pages[request.url.params.get("page", "1")]
        return httpx.Response(200, json=items, headers={"x-next-page": nxt})

    api = api_with(handler)
    assert [x["i"] for x in api.paged("issues")] == [1, 2, 3]
    assert all(p["per_page"] == "100" for p in seen)
    seen.clear()
    assert [x["i"] for x in api.paged("issues", limit=2)] == [1, 2]
    assert len(seen) == 1  # stopped without fetching page 2


def test_post_put_and_raw():
    def handler(request):
        if request.method == "GET":
            return httpx.Response(200, content=b"\x00bytes")
        return httpx.Response(201, json={"method": request.method, "body": request.content.decode()})

    api = api_with(handler)
    assert api.post("issues", json={"a": 1})["method"] == "POST"
    assert api.put("issues/1", json={"a": 2})["method"] == "PUT"
    assert api.raw("uploads/x") == b"\x00bytes"


def test_404_is_not_found_and_allow_passes_through():
    api = api_with(lambda r: httpx.Response(404))
    with pytest.raises(NotFound):
        api.get("projects/nope")
    assert api._send("GET", "projects/nope", allow=(404,)).status_code == 404


def test_refusal_uses_the_need_hint():
    api = api_with(lambda r: httpx.Response(403))
    with pytest.raises(Unavailable, match=r"refused the request \(403\): check the token's scopes \(api\)"):
        api.get("projects")
    with pytest.raises(Unavailable, match="needs read_api"):
        api._send("GET", "projects", need="needs read_api")


def test_429_names_retry_after():
    api = api_with(lambda r: httpx.Response(429, headers={"Retry-After": "42"}))
    with pytest.raises(Unavailable, match=r"rate limit reached; retry after 42 s"):
        api.get("projects")


def test_unreachable_is_unavailable_without_the_token():
    def handler(request):
        raise httpx.ConnectError("boom", request=request)

    with pytest.raises(Unavailable) as e:
        api_with(handler).get("projects")
    assert TOKEN not in str(e.value) and "unreachable" in str(e.value)


def test_errors_never_echo_the_token():
    for status in (401, 403, 429, 500):
        api = api_with(lambda r, s=status: httpx.Response(s, headers={"Retry-After": "3"}, text=TOKEN))
        with pytest.raises(Unavailable) as e:
            api.get("projects")
        assert TOKEN not in str(e.value) and "PRIVATE-TOKEN" not in str(e.value)

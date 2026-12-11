import json

import httpx
import pytest

from assay.errors import Unavailable
from assay.vendors.github import GitHubAPI, api_base, graphql_url

TOKEN = "ghp_supersecret123"


def test_connectors_module_re_exports_the_same_class():
    from assay.connectors import github_api
    from assay.vendors import github
    assert github_api.GitHubAPI is github.GitHubAPI


def test_api_base():
    assert api_base(None) == api_base("github.com") == api_base("www.github.com") == "https://api.github.com"
    assert api_base("ghe.acme.io") == "https://ghe.acme.io/api/v3"


def test_graphql_url():
    assert graphql_url("https://api.github.com") == "https://api.github.com/graphql"
    assert graphql_url("https://api.github.com/") == "https://api.github.com/graphql"
    assert graphql_url("https://ghe.acme.io/api/v3") == "https://ghe.acme.io/api/graphql"
    assert graphql_url("https://ghe.acme.io/api/v3/") == "https://ghe.acme.io/api/graphql"


def api_with(handler, base="https://api.github.com"):
    return GitHubAPI(TOKEN, "o/app", api=base, transport=httpx.MockTransport(handler))


def test_graphql_posts_to_the_absolute_url_and_returns_data():
    seen = {}

    def handler(request: httpx.Request):
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"data": {"x": 1}})

    api = api_with(handler, "https://ghe.acme.io/api/v3")
    assert api.graphql("query{x}", {"a": 1}) == {"x": 1}
    assert seen["url"] == "https://ghe.acme.io/api/graphql"
    assert seen["body"] == {"query": "query{x}", "variables": {"a": 1}}


@pytest.mark.parametrize("response", [
    httpx.Response(200, json={"errors": [{"message": f"bad {TOKEN}"}]}),
    httpx.Response(502, text="bad gateway"),
])
def test_graphql_errors_never_echo_the_token(response):
    api = api_with(lambda request: response)
    with pytest.raises(Unavailable) as e:
        api.graphql("query{x}", {})
    assert TOKEN not in str(e.value)


@pytest.mark.parametrize("response", [
    httpx.Response(200, text="<html>not json</html>"),
    httpx.Response(200, json={}),
    httpx.Response(200, json={"data": None}),
    httpx.Response(200, json=["not", "an", "object"]),
])
def test_graphql_without_data_is_unavailable(response):
    api = api_with(lambda request: response)
    with pytest.raises(Unavailable, match="GitHub GraphQL returned no data"):
        api.graphql("query{x}", {})

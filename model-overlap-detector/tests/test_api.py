import base64
import json

import pytest

from overlap_detector.auth import TokenProvider
from overlap_detector.fabric_api import (
    ApiClient, ApiError, ModelRef, WorkspaceRef, fetch_definitions, fetch_refresh_histories, get_definition,
    list_workspaces, resolve_workspaces,
)  # fmt: skip


class FakeTransport:
    """Scripted transport: routes by (method, url-prefix) to a list of responses."""

    def __init__(self, routes):
        self.routes = {k: list(v) for k, v in routes.items()}
        self.calls = []

    def __call__(self, method, url, headers, body):
        self.calls.append((method, url, headers))
        for (m, prefix), queue in self.routes.items():
            if m == method and url.startswith(prefix):
                status, hdrs, data = queue.pop(0) if len(queue) > 1 else queue[0]
                return status, hdrs, json.dumps(data).encode() if data is not None else b""
        raise AssertionError(f"unrouted {method} {url}")


def client(routes, **kw):
    tokens = TokenProvider(fetcher=lambda res: (f"tok-{res[-6:]}", 9e12))
    t = FakeTransport(routes)
    return ApiClient(tokens, transport=t, sleep=lambda _s: None, **kw), t


F = "https://api.fabric.microsoft.com/v1"
P = "https://api.powerbi.com/v1.0/myorg"


def test_token_provider_caches_per_resource():
    n = {"calls": 0}

    def fetch(res):
        n["calls"] += 1
        return "t", 9e12

    tp = TokenProvider(fetcher=fetch)
    tp.get("a"), tp.get("a"), tp.get("b")
    assert n["calls"] == 2
    tp.get("a", force=True)
    assert n["calls"] == 3


def test_retries_throttling_then_succeeds_and_honours_retry_after():
    sleeps = []
    api, t = client({("GET", F + "/workspaces"): [(429, {"retry-after": "3"}, None), (200, {}, {"value": [{"id": "1", "displayName": "B"}]})]})
    api._sleep = sleeps.append  # noqa: SLF001
    assert [w.name for w in list_workspaces(api)] == ["B"] and sleeps == [3.0]


def test_401_triggers_one_token_refresh():
    api, t = client({("GET", F + "/workspaces"): [(401, {}, None), (200, {}, {"value": []})]})
    assert list_workspaces(api) == []
    assert len(t.calls) == 2


def test_gives_up_with_api_error_on_persistent_failure():
    api, _ = client({("GET", F + "/workspaces"): [(503, {}, None)]}, max_retries=2)
    with pytest.raises(ApiError) as err:
        list_workspaces(api)
    assert err.value.status == 503


def test_paging_with_continuation_token():
    api, t = client({("GET", F + "/workspaces"): [(200, {}, {"value": [{"id": "1", "displayName": "A"}], "continuationToken": "x y"}),
                                                  (200, {}, {"value": [{"id": "2", "displayName": "B"}]})]})  # fmt: skip
    assert [w.id for w in list_workspaces(api)] == ["1", "2"]
    assert "continuationToken=x%20y" in t.calls[1][1]


def test_resolve_by_name_id_and_pattern_and_missing():
    rows = {"value": [{"id": "i1", "displayName": "CESBI_Dev"}, {"id": "i2", "displayName": "CESBI_Prod"}, {"id": "i3", "displayName": "Other"}]}
    api, _ = client({("GET", F + "/workspaces"): [(200, {}, rows)]})
    assert [w.name for w in resolve_workspaces(api, ["cesbi_dev"])] == ["CESBI_Dev"]
    assert [w.name for w in resolve_workspaces(api, ["CESBI_*"])] == ["CESBI_Dev", "CESBI_Prod"]
    assert [w.id for w in resolve_workspaces(api, ["i3"])] == ["i3"]
    with pytest.raises(ApiError):
        resolve_workspaces(api, ["nope"])


def b64(text):
    return base64.b64encode(text.encode()).decode()


MODEL = ModelRef("m1", "Sales", WorkspaceRef("w1", "WS"))
DEF_URL = f"{F}/workspaces/w1/semanticModels/m1/getDefinition"


def test_get_definition_long_running_operation():
    parts = {"definition": {"parts": [
        {"path": "definition/tables/T.tmdl", "payload": b64("table T\n"), "payloadType": "InlineBase64"},
        {"path": ".platform", "payload": b64("{}"), "payloadType": "InlineBase64"}]}}  # fmt: skip
    api, _ = client({
        ("POST", DEF_URL): [(202, {"location": F + "/operations/op1", "retry-after": "1"}, None)],
        ("GET", F + "/operations/op1/result"): [(200, {}, parts)],
        ("GET", F + "/operations/op1"): [(200, {}, {"status": "Running"}), (200, {}, {"status": "Succeeded"})],
    })  # fmt: skip
    assert get_definition(api, MODEL) == {"definition/tables/T.tmdl": "table T\n"}


def test_get_definition_synchronous_and_failures_are_captured_in_fetch():
    ok = {"definition": {"parts": [{"path": "definition/tables/T.tmdl", "payload": b64("table T\n"), "payloadType": "InlineBase64"}]}}
    api, _ = client({("POST", DEF_URL): [(200, {}, ok)]})
    res = fetch_definitions(api, [MODEL], workers=1)
    assert res[0].files and res[0].error is None
    api2, _ = client({("POST", DEF_URL): [(403, {}, {"error": "Forbidden"})]})
    bad = fetch_definitions(api2, [MODEL], workers=1)
    assert bad[0].files is None and "no access" in bad[0].error


def test_definition_cache_roundtrip(tmp_path):
    ok = {"definition": {"parts": [{"path": "definition/tables/T.tmdl", "payload": b64("table T\n"), "payloadType": "InlineBase64"}]}}
    api, t = client({("POST", DEF_URL): [(200, {}, ok)]})
    fetch_definitions(api, [MODEL], workers=1, cache_dir=tmp_path)
    fetch_definitions(api, [MODEL], workers=1, cache_dir=tmp_path)
    assert len([c for c in t.calls if c[0] == "POST"]) == 1


def test_refresh_history_errors_are_mapped_not_raised():
    url = f"{P}/groups/w1/datasets/m1/refreshes"
    api, _ = client({("GET", url): [(415, {}, {"error": {"message": "Model-based dataset only"}})]})
    h, err = fetch_refresh_histories(api, [MODEL], workers=1)["m1"]
    assert h is None and "not supported" in err
    api, _ = client({("GET", url): [(403, {}, None)]})
    assert "permission" in fetch_refresh_histories(api, [MODEL], workers=1)["m1"][1]
    api, _ = client({("GET", url): [(200, {}, {"value": [{"status": "Completed"}]})]})
    assert fetch_refresh_histories(api, [MODEL], workers=1)["m1"] == ([{"status": "Completed"}], None)

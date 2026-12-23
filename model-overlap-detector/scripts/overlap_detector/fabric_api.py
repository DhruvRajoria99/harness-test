"""Fabric / Power BI REST access: workspaces, semantic-model definitions (TMDL), refresh history.

Standard library only.  Handles 429 / 5xx retry with ``Retry-After``, one silent token refresh on 401,
continuation paging, and Fabric long-running operations (202 + poll + ``/result``).
"""

from __future__ import annotations

import base64
import fnmatch
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path

from overlap_detector.auth import FABRIC_RESOURCE, POWERBI_RESOURCE, TokenProvider

FABRIC = "https://api.fabric.microsoft.com/v1"
POWERBI = "https://api.powerbi.com/v1.0/myorg"

Transport = Callable[[str, str, dict[str, str], bytes | None], tuple[int, dict[str, str], bytes]]


class ApiError(Exception):
    """An HTTP error response."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(f"HTTP {status}: {message}")
        self.status = status
        self.message = message


@dataclass
class Response:
    """A decoded API response."""

    status: int
    headers: dict[str, str]
    data: dict | list | None


def _urllib_transport(method: str, url: str, headers: dict[str, str], body: bytes | None) -> tuple[int, dict[str, str], bytes]:
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=90) as resp:  # noqa: S310 - fixed https hosts
            return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()
    except urllib.error.HTTPError as err:
        return err.code, {k.lower(): v for k, v in err.headers.items()}, err.read()


class ApiClient:
    """Authenticated JSON client with retry/backoff."""

    def __init__(self, tokens: TokenProvider, *, max_retries: int = 6, transport: Transport | None = None, sleep: Callable[[float], None] = time.sleep) -> None:
        self.tokens = tokens
        self.max_retries = max_retries
        self._send = transport or _urllib_transport
        self._sleep = sleep

    def request(self, method: str, url: str, resource: str, body: dict | None = None) -> Response:
        """Send a request, retrying throttling / transient failures."""
        payload = json.dumps(body).encode() if body is not None else (b"" if method == "POST" else None)
        refreshed = False
        for attempt in range(self.max_retries + 1):
            headers = {"Authorization": f"Bearer {self.tokens.get(resource)}", "Content-Type": "application/json"}
            try:
                status, hdrs, raw = self._send(method, url, headers, payload)
            except (urllib.error.URLError, TimeoutError, ConnectionError) as err:
                if attempt == self.max_retries:
                    raise ApiError(0, f"network error: {err}") from err
                self._sleep(min(2**attempt, 30))
                continue
            if status == 401 and not refreshed:
                self.tokens.get(resource, force=True)
                refreshed = True
                continue
            if status in (429, 500, 502, 503, 504) and attempt < self.max_retries:
                self._sleep(min(float(hdrs.get("retry-after", 0) or 0) or 2**attempt, 60))
                continue
            if status >= 400:
                raise ApiError(status, raw.decode("utf-8", "replace")[:300])
            return Response(status, hdrs, json.loads(raw) if raw else None)
        raise ApiError(0, "retries exhausted")


@dataclass
class WorkspaceRef:
    """A Fabric workspace."""

    id: str
    name: str


@dataclass
class ModelRef:
    """A semantic model item."""

    id: str
    name: str
    workspace: WorkspaceRef


def _paged(api: ApiClient, url: str, resource: str) -> list[dict]:
    items: list[dict] = []
    next_url: str | None = url
    while next_url:
        data = api.request("GET", next_url, resource).data or {}
        items.extend(data.get("value", []))  # type: ignore[union-attr]
        if data.get("continuationUri"):  # type: ignore[union-attr]
            next_url = data["continuationUri"]  # type: ignore[index]
        elif data.get("continuationToken"):  # type: ignore[union-attr]
            sep = "&" if "?" in url else "?"
            next_url = f"{url}{sep}continuationToken={urllib.parse.quote(data['continuationToken'])}"  # type: ignore[index]
        else:
            next_url = None
    return items


def list_workspaces(api: ApiClient) -> list[WorkspaceRef]:
    """All workspaces visible to the signed-in user."""
    rows = _paged(api, f"{FABRIC}/workspaces", FABRIC_RESOURCE)
    return sorted((WorkspaceRef(r["id"], r.get("displayName", "?")) for r in rows), key=lambda w: w.name.lower())


def resolve_workspaces(api: ApiClient, selectors: list[str]) -> list[WorkspaceRef]:
    """Resolve names (exact, case-insensitive), ids, or ``*`` / ``?`` patterns to workspaces."""
    available = list_workspaces(api)
    chosen: dict[str, WorkspaceRef] = {}
    for sel in selectors:
        hits = [
            w for w in available
            if w.id.lower() == sel.lower() or w.name.lower() == sel.lower()
            or (any(c in sel for c in "*?[") and fnmatch.fnmatchcase(w.name.lower(), sel.lower()))
        ]  # fmt: skip
        if not hits:
            raise ApiError(404, f"workspace not found or not accessible: {sel!r}")
        chosen.update({w.id: w for w in hits})
    return list(chosen.values())


def list_models(api: ApiClient, ws: WorkspaceRef) -> list[ModelRef]:
    """Semantic models in a workspace."""
    rows = _paged(api, f"{FABRIC}/workspaces/{ws.id}/semanticModels", FABRIC_RESOURCE)
    return [ModelRef(r["id"], r.get("displayName", "?"), ws) for r in rows]


def get_definition(api: ApiClient, model: ModelRef, *, timeout_s: float = 240) -> dict[str, str]:
    """Fetch the TMDL definition as ``{path: text}`` (handles the long-running-operation flow)."""
    url = f"{FABRIC}/workspaces/{model.workspace.id}/semanticModels/{model.id}/getDefinition?format=TMDL"
    resp = api.request("POST", url, FABRIC_RESOURCE)
    if resp.status == 202:
        location = resp.headers.get("location")
        if not location:
            raise ApiError(502, "getDefinition returned 202 without a Location header")
        deadline = time.time() + timeout_s
        wait = float(resp.headers.get("retry-after", 2) or 2)
        while True:
            if time.time() > deadline:
                raise ApiError(408, "getDefinition timed out")
            api._sleep(min(max(wait, 1), 5))  # noqa: SLF001
            state = api.request("GET", location, FABRIC_RESOURCE)
            status = (state.data or {}).get("status") if isinstance(state.data, dict) else None
            if status == "Succeeded":
                resp = api.request("GET", f"{location}/result", FABRIC_RESOURCE)
                break
            if status in ("Failed", "Cancelled"):
                raise ApiError(500, json.dumps(state.data)[:300])
            wait = float(state.headers.get("retry-after", 2) or 2)
    parts = ((resp.data or {}).get("definition") or {}).get("parts") if isinstance(resp.data, dict) else None
    if not parts:
        raise ApiError(502, "no definition returned")
    return {
        p["path"]: base64.b64decode(p["payload"]).decode("utf-8")
        for p in parts
        if p.get("payloadType") == "InlineBase64" and p["path"].lower().endswith(".tmdl")
    }


def get_refresh_history(api: ApiClient, model: ModelRef, top: int = 20) -> list[dict]:
    """Recent refreshes (newest first). Needs Write permission on the dataset; raises ApiError otherwise."""
    url = f"{POWERBI}/groups/{model.workspace.id}/datasets/{model.id}/refreshes?$top={top}"
    data = api.request("GET", url, POWERBI_RESOURCE).data
    return list((data or {}).get("value", [])) if isinstance(data, dict) else []


@dataclass
class FetchResult:
    """Outcome of fetching one model's definition."""

    model: ModelRef
    files: dict[str, str] | None
    error: str | None


def fetch_definitions(
    api: ApiClient, models: list[ModelRef], *, workers: int = 6, cache_dir: Path | None = None,
    refresh_cache: bool = False, progress: Callable[[int, int, str], None] | None = None,
) -> list[FetchResult]:  # fmt: skip
    """Fetch TMDL for many models in parallel, optionally through an on-disk cache."""

    def one(model: ModelRef) -> FetchResult:
        cache_file = cache_dir / f"{model.id}.json" if cache_dir else None
        if cache_file and cache_file.exists() and not refresh_cache:
            return FetchResult(model, json.loads(cache_file.read_text(encoding="utf-8")), None)
        try:
            files = get_definition(api, model)
        except ApiError as err:
            return FetchResult(model, None, _clean_export_error(err))
        if cache_file:
            cache_dir.mkdir(parents=True, exist_ok=True)  # type: ignore[union-attr]
            cache_file.write_text(json.dumps(files), encoding="utf-8")
        return FetchResult(model, files, None)

    results: list[FetchResult] = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(one, m): m for m in models}
        for done, fut in enumerate(as_completed(futures), 1):
            res = fut.result()
            results.append(res)
            if progress:
                progress(done, len(models), res.model.name)
    order = {m.id: i for i, m in enumerate(models)}
    return sorted(results, key=lambda r: order[r.model.id])


def fetch_refresh_histories(
    api: ApiClient, models: list[ModelRef], *, workers: int = 8, top: int = 20,
    progress: Callable[[int, int, str], None] | None = None,
) -> dict[str, tuple[list[dict] | None, str | None]]:  # fmt: skip
    """``{model_id: (history, error)}`` fetched in parallel; errors are captured, never raised."""

    def one(model: ModelRef) -> tuple[str, tuple[list[dict] | None, str | None]]:
        try:
            return model.id, (get_refresh_history(api, model, top), None)
        except ApiError as err:
            return model.id, (None, _clean_refresh_error(err))

    out: dict[str, tuple[list[dict] | None, str | None]] = {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for done, fut in enumerate(as_completed([pool.submit(one, m) for m in models]), 1):
            mid, value = fut.result()
            out[mid] = value
            if progress:
                progress(done, len(models), mid)
    return out


@dataclass
class DatasetInfo:
    """Ownership details from the Power BI dataset record (the Fabric items API carries none)."""

    owner: str | None  # `configuredBy`: usually the owner's email / UPN
    created: str | None
    web_url: str | None


def fetch_dataset_info(
    api: ApiClient, workspaces: list[WorkspaceRef], *, workers: int = 6
) -> tuple[dict[str, DatasetInfo], dict[str, str]]:
    """Owner details for every model, ONE request per workspace.

    Returns ``({model_id: DatasetInfo}, {workspace_id: error})``. A workspace whose dataset list cannot be
    read is reported in the second dict, never raised: owners are context, not a reason to stop a scan.
    Power BI dataset ids equal the Fabric semantic-model item ids.
    """

    def one(ws: WorkspaceRef) -> tuple[str, dict[str, DatasetInfo] | str]:
        try:
            rows = _paged(api, f"{POWERBI}/groups/{ws.id}/datasets", POWERBI_RESOURCE)
        except ApiError as err:
            if err.status in (401, 403):
                return ws.id, "no access to the Power BI dataset list (owner not available)"
            return ws.id, f"dataset list request failed ({err})"[:160]
        return ws.id, {
            r["id"]: DatasetInfo(r.get("configuredBy") or None, r.get("createdDate"), r.get("webUrl")) for r in rows if "id" in r
        }

    info: dict[str, DatasetInfo] = {}
    errors: dict[str, str] = {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for fut in as_completed([pool.submit(one, w) for w in workspaces]):
            ws_id, value = fut.result()
            if isinstance(value, str):
                errors[ws_id] = value
            else:
                info.update(value)
    return info, errors


def _clean_refresh_error(err: ApiError) -> str:
    if err.status == 415:  # validated on a real tenant: system models (e.g. Usage Metrics) and some DQ models
        return "refresh history API not supported for this dataset type (system or non-model-based dataset)"
    if err.status in (401, 403):
        return "no permission to read refresh history (needs Write access on the semantic model)"
    if err.status == 404:
        return "refresh history not available for this item (not found / not a refreshable dataset)"
    return f"refresh history request failed ({err})"[:160]


def _clean_export_error(err: ApiError) -> str:
    low = err.message.lower()
    if err.status in (401, 403) or "forbidden" in low:
        return "no access to the model definition"
    if "capacity" in low or "workload" in low:
        return "definition not available (capacity paused or workload failed)"
    return f"export failed ({err})"[:160]

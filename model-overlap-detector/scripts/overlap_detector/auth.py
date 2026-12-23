"""Token acquisition.

``interactive`` (default when azure-identity is installed) opens a browser sign-in as the current user.
``device`` uses the device-code flow.  ``az`` borrows an existing ``az login`` session.
Tokens are cached per resource until shortly before expiry.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import time
from collections.abc import Callable

FABRIC_RESOURCE = "https://api.fabric.microsoft.com"
POWERBI_RESOURCE = "https://analysis.windows.net/powerbi/api"


class AuthError(RuntimeError):
    """Raised when a token cannot be obtained."""


class TokenProvider:
    """Returns bearer tokens for a resource, caching until near expiry."""

    def __init__(self, mode: str = "auto", tenant: str | None = None, fetcher: Callable[[str], tuple[str, float]] | None = None) -> None:
        self.mode = mode
        self.tenant = tenant
        self._fetch = fetcher or self._default_fetch
        self._cache: dict[str, tuple[str, float]] = {}
        self._credential = None

    def get(self, resource: str, *, force: bool = False) -> str:
        """Return a valid token for ``resource``."""
        cached = self._cache.get(resource)
        if cached and not force and cached[1] - 120 > time.time():
            return cached[0]
        token, expires = self._fetch(resource)
        self._cache[resource] = (token, expires)
        return token

    def _default_fetch(self, resource: str) -> tuple[str, float]:
        mode = self.mode
        if mode == "auto":
            mode = "interactive" if _has_azure_identity() else "az"
        if mode == "az":
            return self._from_az(resource)
        return self._from_azure_identity(resource, mode)

    def _from_az(self, resource: str) -> tuple[str, float]:
        az = shutil.which("az")
        if not az:
            raise AuthError("Azure CLI ('az') not found. Install it and run `az login`, or use --auth interactive.")
        cmd = [az, "account", "get-access-token", "--resource", resource, "--output", "json"]
        if self.tenant:
            cmd += ["--tenant", self.tenant]
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            raise AuthError(f"az get-access-token failed: {proc.stderr.strip()[:300]}")
        data = json.loads(proc.stdout)
        expires = float(data["expires_on"]) if "expires_on" in data else time.time() + 50 * 60
        return data["accessToken"], expires

    def _from_azure_identity(self, resource: str, mode: str) -> tuple[str, float]:
        if not _has_azure_identity():
            raise AuthError("azure-identity is not installed (pip install azure-identity) - or use --auth az.")
        from azure.identity import DeviceCodeCredential, InteractiveBrowserCredential  # pylint: disable=import-outside-toplevel

        if self._credential is None:
            cls = DeviceCodeCredential if mode == "device" else InteractiveBrowserCredential
            self._credential = cls(tenant_id=self.tenant) if self.tenant else cls()
        tok = self._credential.get_token(f"{resource}/.default")
        return tok.token, float(tok.expires_on)


def _has_azure_identity() -> bool:
    import importlib.util  # pylint: disable=import-outside-toplevel

    try:
        return importlib.util.find_spec("azure.identity") is not None
    except (ImportError, ValueError):
        return False

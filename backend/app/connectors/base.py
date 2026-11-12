"""What every connector shares: the item it produces and a polite HTTP client."""
import asyncio
from dataclasses import dataclass, field
from typing import Any

import httpx

MAX_RETRY_WAIT_SECONDS = 60


class ConnectorError(Exception):
    """A sync problem worth showing to the project's admins. Never include secrets in the message."""


@dataclass
class Item:
    """One document's worth of text from a source, before redaction."""

    external_id: str
    title: str
    source_type: str  # chat | issue | error | commit | code | doc
    text: str
    url: str | None = None
    # People named in the item (chat speakers, issue assignees): redacted by name and remembered
    # as hashes, like the participants of an imported chat.
    names: list[str] = field(default_factory=list)


@dataclass
class SyncResult:
    items: list[Item]
    cursor: dict[str, Any]
    # External-id prefixes whose items are listed in full, so documents with that prefix that
    # are missing were deleted at the source. Incremental syncs return only what changed.
    complete: tuple[str, ...] = ()
    # Ids that still exist at the source but weren't re-read because they haven't changed.
    keep: set[str] = field(default_factory=set)


def describe_status(response: httpx.Response, service: str) -> str:
    if response.status_code in (401, 403):
        return f"{service} rejected the token ({response.status_code}). Check it and its permissions."
    if response.status_code == 404:
        return f"{service} returned 404: check the names you entered, and that the token can see them."
    return f"{service} returned an error ({response.status_code})."


class Http:
    """An httpx client that waits out rate limits and turns failures into ConnectorErrors."""

    def __init__(self, service: str, *, base_url: str = "", headers: dict | None = None, auth=None) -> None:
        self.service = service
        self.client = httpx.AsyncClient(
            base_url=base_url, headers=headers or {}, auth=auth, timeout=30, follow_redirects=True,
        )

    async def __aenter__(self) -> "Http":
        return self

    async def __aexit__(self, *exc) -> None:
        await self.client.aclose()

    async def request(self, method: str, url: str, **kwargs) -> httpx.Response:
        for attempt in range(4):
            try:
                response = await self.client.request(method, url, **kwargs)
            except httpx.HTTPError as exc:
                raise ConnectorError(f"Couldn't reach {self.service}: {type(exc).__name__}.")
            if response.status_code == 429 and attempt < 3:
                wait = float(response.headers.get("Retry-After") or 5 * (attempt + 1))
                await asyncio.sleep(min(wait, MAX_RETRY_WAIT_SECONDS))
                continue
            if response.status_code >= 400:
                raise ConnectorError(describe_status(response, self.service))
            return response
        raise ConnectorError(f"{self.service} kept rate-limiting the sync. It will try again later.")

    async def get(self, url: str, **kwargs) -> httpx.Response:
        return await self.request("GET", url, **kwargs)

    async def json(self, url: str, **kwargs) -> Any:
        return (await self.get(url, **kwargs)).json()

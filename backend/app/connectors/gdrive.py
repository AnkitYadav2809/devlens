"""Google Drive: Docs, Sheets, Slides and text files in one shared folder (and its subfolders).

Uses a Google Cloud service account, so no OAuth sign-in flow is needed: create the
account, download its JSON key, and share the Drive folder with the account's email as
a Viewer. The Drive API is free; it only needs enabling in the Cloud project.
"""
import json
import time

import jwt

from app.knowledge import extract
from app.connectors.base import ConnectorError, Http, Item, SyncResult
from app.connectors.tokens import refresh_google
from app.core.config import settings

API = "https://www.googleapis.com/drive/v3"
SCOPE = "https://www.googleapis.com/auth/drive.readonly"
FOLDER = "application/vnd.google-apps.folder"
EXPORTS = {
    "application/vnd.google-apps.document": "text/plain",
    "application/vnd.google-apps.spreadsheet": "text/csv",
    "application/vnd.google-apps.presentation": "text/plain",
}
DOWNLOADS = {"text/plain", "text/markdown", "text/csv", "application/json", "text/x-log"}
MAX_FILES = 500
MAX_DEPTH = 4


def _key(secret: dict) -> dict:
    try:
        key = json.loads(secret.get("service_account_json") or "")
    except json.JSONDecodeError:
        raise ConnectorError("Paste the service account's JSON key file.")
    if key.get("type") != "service_account" or not key.get("private_key") or not key.get("client_email"):
        raise ConnectorError("That isn't a service account key: download one from Google Cloud → IAM → Service accounts.")
    return key


async def client(secret: dict) -> Http:
    """A Drive client from a Google sign-in (OAuth) or a service account key."""
    if secret.get("refresh_token"):
        await refresh_google(secret)
        return Http("Google Drive", base_url=API, headers={"Authorization": f"Bearer {secret['access_token']}"})
    key = _key(secret)
    now = int(time.time())
    assertion = jwt.encode(
        {"iss": key["client_email"], "scope": SCOPE, "aud": key.get("token_uri", "https://oauth2.googleapis.com/token"),
         "iat": now, "exp": now + 3600},
        key["private_key"], algorithm="RS256",
    )
    async with Http("Google") as auth:
        token = (await auth.request("POST", key.get("token_uri", "https://oauth2.googleapis.com/token"), data={
            "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": assertion,
        })).json()["access_token"]
    return Http("Google Drive", base_url=API, headers={"Authorization": f"Bearer {token}"})


def _folder_id(config: dict) -> str:
    folder = (config.get("folder") or "").strip()
    # Accept a pasted folder link.
    if "/folders/" in folder:
        folder = folder.split("/folders/", 1)[1].split("?")[0].split("/")[0]
    if not folder:
        raise ConnectorError("Enter the Drive folder's link or id.")
    return folder


async def _list(drive: Http, folder: str, depth: int = 0):
    page = None
    while True:
        params = {
            "q": f"'{folder}' in parents and trashed = false",
            "fields": "nextPageToken, files(id, name, mimeType, modifiedTime, webViewLink, size)",
            "pageSize": 200, "supportsAllDrives": "true", "includeItemsFromAllDrives": "true",
        }
        if page:
            params["pageToken"] = page
        data = await drive.json("/files", params=params)
        for f in data.get("files", []):
            if f["mimeType"] == FOLDER:
                if depth < MAX_DEPTH:
                    async for sub in _list(drive, f["id"], depth + 1):
                        yield sub
            else:
                yield f
        page = data.get("nextPageToken")
        if not page:
            return


async def sync(config: dict, secret: dict, cursor: dict) -> SyncResult:
    folder = _folder_id(config)
    modified = dict(cursor.get("modified") or {})
    # Files that couldn't be read: {id: [modifiedTime, reason]}. Not retried until they change.
    unreadable = dict(cursor.get("unreadable") or {})
    still_unreadable: dict[str, list[str]] = {}
    items, present, skipped = [], set(), []
    async with await client(secret) as drive:
        async for f in _list(drive, folder):
            if len(present) >= MAX_FILES:
                break
            document = extract.kind_of(f["name"], f["mimeType"])
            if f["mimeType"] in EXPORTS:
                url, params = f"/files/{f['id']}/export", {"mimeType": EXPORTS[f["mimeType"]]}
            elif document or f["mimeType"] in DOWNLOADS or f["name"].endswith((".md", ".txt", ".log")):
                limit = settings.DOCUMENT_MAX_BYTES if document else settings.IMPORT_MAX_BYTES
                if int(f.get("size") or 0) > limit:
                    skipped.append(f"{f['name'][:60]}: larger than {limit // 1_000_000} MB")
                    continue
                url, params = f"/files/{f['id']}", {"alt": "media", "supportsAllDrives": "true"}
            else:
                continue  # images, videos, old .doc/.xls/.ppt and other formats aren't read
            failed = unreadable.get(f["id"])
            if failed and failed[0] == f["modifiedTime"]:
                still_unreadable[f["id"]] = failed
                skipped.append(f"{f['name'][:60]}: {failed[1]}")
                continue
            present.add(f["id"])
            if modified.get(f["id"]) == f["modifiedTime"]:
                continue
            data = (await drive.get(url, params=params)).content
            if document:
                try:
                    text = await extract.extract_document(document, data)
                except extract.ExtractError as exc:
                    # Not "present": an older readable version of it is removed rather than kept stale.
                    present.discard(f["id"])
                    still_unreadable[f["id"]] = [f["modifiedTime"], str(exc)[:200]]
                    skipped.append(f"{f['name'][:60]}: {exc}")
                    continue
            else:
                text = data.decode("utf-8", "replace")
            items.append(Item(
                external_id=f"gdrive:{f['id']}", title=f["name"][:300],
                source_type="doc", text=text[: settings.IMPORT_MAX_BYTES], url=f.get("webViewLink"),
            ))
            modified[f["id"]] = f["modifiedTime"]
    # Unchanged files aren't re-read, so tell the sync which ones still exist.
    return SyncResult(items=items, cursor={**cursor, "modified": {k: v for k, v in modified.items() if k in present},
                                           "unreadable": still_unreadable},
                      complete=("gdrive:",), keep={f"gdrive:{i}" for i in present}, skipped=skipped)


async def test(config: dict, secret: dict) -> str:
    folder = _folder_id(config)
    who = "your Google account" if secret.get("refresh_token") else _key(secret)["client_email"]
    async with await client(secret) as drive:
        try:
            meta = await drive.json(f"/files/{folder}", params={"fields": "name", "supportsAllDrives": "true"})
        except ConnectorError:
            raise ConnectorError(f"Google Drive can't see that folder from {who}. Check the link, or share it as a Viewer.")
    return f"Connected: DevLens can read the folder \"{meta['name']}\"."

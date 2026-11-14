"""Code awareness: which files of a repository to index, and how to cut them into chunks.

Code chunks carry their file path and line numbers, so answers can cite "app/db.py lines
40-75" and link to them.
"""
import asyncio
import os
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath

from app.connectors.base import ConnectorError, Item, SyncResult
from app.core.config import settings

CODE_EXTENSIONS = {
    ".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".go", ".java", ".kt", ".kts", ".scala", ".rb", ".php",
    ".cs", ".rs", ".c", ".h", ".cc", ".cpp", ".hpp", ".swift", ".m", ".dart", ".lua", ".ex", ".exs", ".erl",
    ".sql", ".sh", ".bash", ".ps1", ".tf", ".hcl", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf",
    ".gradle", ".vue", ".svelte", ".graphql", ".proto", ".md", ".rst",
}
CODE_FILENAMES = {"Dockerfile", "Makefile", "Procfile", "Jenkinsfile", "docker-compose.yml"}
SKIP_DIRS = {
    ".git", "node_modules", "vendor", "dist", "build", "out", "target", ".next", ".nuxt", "coverage",
    "__pycache__", ".venv", "venv", "env", ".tox", ".mypy_cache", ".pytest_cache", ".idea", ".vscode",
    "bower_components", ".gradle", "Pods", "DerivedData",
}
# Credentials files are never indexed, even though redaction would catch most of what's in them.
SKIP_NAMES = {".env", "id_rsa", "id_ed25519", "credentials.json", "secrets.yaml", "secrets.yml"}
SKIP_SUFFIXES = (".min.js", ".min.css", ".lock", "-lock.json", ".map", ".pem", ".key", ".p12", ".pfx")
# Generated and minified files have very long lines and say nothing useful.
MAX_LINE_CHARS = 1000

CHUNK_CHARS = 1500
COMMIT_DAYS = 30


def wanted(path: str, size: int | None = None) -> bool:
    p = PurePosixPath(path)
    if any(part in SKIP_DIRS for part in p.parts[:-1]):
        return False
    name = p.name
    if name in SKIP_NAMES or name.startswith(".env") or name.endswith(SKIP_SUFFIXES):
        return False
    if size is not None and size > settings.CODE_MAX_FILE_BYTES:
        return False
    return p.suffix.lower() in CODE_EXTENSIONS or name in CODE_FILENAMES


def decode_source(data: bytes) -> str | None:
    """Text of a source file, or None for binaries and generated files."""
    if b"\0" in data[:4096]:
        return None
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if not text.strip() or any(len(line) > MAX_LINE_CHARS for line in text.splitlines()[:200]):
        return None
    return text


def chunk_code(path: str, text: str) -> list[str]:
    """Cut a file into chunks of whole lines, preferring to cut before top-level definitions.

    Each chunk starts with "File: path (lines a-b)" so the model, and the citation, know
    exactly where it came from.
    """
    lines = text.splitlines()
    chunks, start, size, cut = [], 0, 0, None
    for i, line in enumerate(lines):
        # A line at column zero (not a closing bracket) usually starts a new definition.
        if i > start and line[:1] not in ("", " ", "\t", "}", ")", "]"):
            cut = i
        size += len(line) + 1
        if size >= CHUNK_CHARS:
            end = cut if cut and cut - start >= 10 else i + 1
            chunks.append((start, end))
            start, size, cut = end, sum(len(x) + 1 for x in lines[end:i + 1]), None
    if start < len(lines):
        chunks.append((start, len(lines)))
    return [
        f"File: {path} (lines {a + 1}-{b})\n" + "\n".join(lines[a:b])
        for a, b in chunks if "\n".join(lines[a:b]).strip()
    ]


def is_code_document(source_type: str) -> bool:
    return source_type == "code"


# --- Local folders ------------------------------------------------------------------------

def allowed_roots() -> list[Path]:
    return [Path(r.strip()).expanduser().resolve() for r in settings.CODE_ROOTS.split(",") if r.strip()]


def _inside_roots(folder: Path) -> bool:
    return any(folder == root or root in folder.parents for root in allowed_roots())


def check_folder(path: str) -> Path:
    if not allowed_roots():
        raise ConnectorError("Code folders are turned off on this server. Set CODE_ROOTS in the backend .env.")
    if not (path or "").strip():
        # An empty path would resolve to the server's working directory.
        raise ConnectorError("Choose a folder.")
    folder = Path(path).expanduser().resolve()
    if not _inside_roots(folder):
        raise ConnectorError("That folder is outside the folders this server allows (CODE_ROOTS).")
    if not folder.is_dir():
        raise ConnectorError("That folder doesn't exist on the server.")
    return folder


MAX_LISTED_FOLDERS = 500


def _is_git(folder: Path) -> bool:
    try:
        return (folder / ".git").exists()
    except OSError:
        return False


def list_folders(path: str | None) -> dict:
    """The subfolders an admin can pick from, never outside CODE_ROOTS.

    With no path: the single allowed root's contents, or the list of roots when there are several.
    Hidden folders and the ones a sync skips (node_modules, build output, …) aren't listed, and a
    symlink only counts if where it points is allowed too.
    """
    roots = [r for r in allowed_roots() if r.is_dir()]
    if not allowed_roots():
        raise ConnectorError("Code folders are turned off on this server. Set CODE_ROOTS in the backend .env.")
    if not (path or "").strip():
        if len(roots) != 1:
            return {
                "path": None, "parent": None, "is_git": False, "truncated": False,
                "folders": [{"name": str(r), "path": str(r), "git": _is_git(r)} for r in roots],
            }
        path = str(roots[0])
    folder = check_folder(path)
    try:
        children = sorted(folder.iterdir(), key=lambda p: p.name.lower())
    except PermissionError:
        raise ConnectorError("DevLens isn't allowed to open that folder on the server.")
    folders, truncated = [], False
    for child in children:
        if child.name.startswith(".") or child.name in SKIP_DIRS:
            continue
        try:
            if not child.is_dir():
                continue
            target = child.resolve()
        except OSError:
            continue
        if not _inside_roots(target):
            continue
        if len(folders) >= MAX_LISTED_FOLDERS:
            truncated = True
            break
        folders.append({"name": child.name, "path": str(target), "git": _is_git(target)})
    at_root = folder in roots
    parent = None if at_root else str(folder.parent)
    return {
        "path": str(folder),
        # At a root: "up" leads to the list of roots when there are several, else nowhere.
        "parent": parent,
        "has_root_list": at_root and len(roots) > 1,
        "is_git": _is_git(folder),
        "folders": folders,
        "truncated": truncated,
    }


def _git(folder: Path, *args: str) -> str | None:
    try:
        return subprocess.run(
            ["git", "-C", str(folder), *args], capture_output=True, text=True, timeout=60, check=True,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None


def _list_files(folder: Path) -> list[str]:
    # In a git repository, git knows what's ignored (.gitignore) better than any skip list.
    tracked = _git(folder, "ls-files", "-z")
    if tracked is not None:
        return [p for p in tracked.split("\0") if p]
    found = []
    for root, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")]
        found += [str(Path(root, f).relative_to(folder)) for f in files]
    return found


def commit_items(log: str, prefix: str, url_for=None) -> list[Item]:
    """One document per day of commits, from `git log --format=%H%x1f%aI%x1f%an%x1f%s`-style lines."""
    days: dict[str, list[str]] = {}
    names: dict[str, set[str]] = {}
    for line in log.splitlines():
        parts = line.split("\x1f")
        if len(parts) != 4:
            continue
        sha, when, author, subject = parts
        day = when[:10]
        days.setdefault(day, []).append(f"{when[11:16]} {sha[:8]} {author}: {subject}")
        names.setdefault(day, set()).add(author)
    return [
        Item(
            external_id=f"{prefix}commits:{day}", title=f"Commits on {day}", source_type="commit",
            text=f"Commits on {day}\n" + "\n".join(sorted(lines)), url=url_for(day) if url_for else None,
            names=sorted(names[day]),
        )
        for day, lines in days.items()
    ]


def _read_folder(folder: Path, cursor: dict) -> SyncResult:
    files = [p for p in _list_files(folder) if wanted(p)][: settings.CODE_MAX_FILES]
    items = []
    for rel in files:
        path = folder / rel
        try:
            if path.is_symlink() or path.stat().st_size > settings.CODE_MAX_FILE_BYTES:
                continue
            text = decode_source(path.read_bytes())
        except OSError:
            continue
        if text is not None:
            items.append(Item(external_id=f"code:{rel}", title=rel, source_type="code", text=text))
    since = (datetime.now(timezone.utc) - timedelta(days=COMMIT_DAYS)).date().isoformat()
    log = _git(folder, "log", f"--since={since}", "--format=%H%x1f%aI%x1f%an%x1f%s")
    if log:
        items += commit_items(log, "")
    head = (_git(folder, "rev-parse", "HEAD") or "").strip()
    return SyncResult(items=items, cursor={**cursor, "head": head}, complete=("code:",))


async def sync_folder(config: dict, secret: dict, cursor: dict) -> SyncResult:
    folder = check_folder(config.get("path", ""))
    return await asyncio.to_thread(_read_folder, folder, cursor)


async def test_folder(config: dict, secret: dict) -> str:
    folder = check_folder(config.get("path", ""))
    count = len([p for p in await asyncio.to_thread(_list_files, folder) if wanted(p)])
    return f"Found {count:,} code files" + (f"; the first {settings.CODE_MAX_FILES:,} will be indexed." if count > settings.CODE_MAX_FILES else ".")

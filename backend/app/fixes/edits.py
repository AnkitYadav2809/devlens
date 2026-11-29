"""Turning a model's proposed fix into safe edits of the real files. No model, no network.

DevLens only stores redacted code, so a model that writes a patch from it could write
placeholders (<PERSON_1>, <GITHUB_TOKEN>) into real files, or edit text it never saw.
Edits are therefore exact search/replace pairs, and each must pass every check here:

- the search text appears exactly once in the redacted view the model saw, and exactly once,
  identically, in the real file: so it contains nothing that was redacted;
- the replacement contains no redaction placeholder and nothing secret-shaped;
- the edited file still parses (Python, JSON, YAML, TOML), and the change is small.

Edits that pass are applied to the real file; the diff shown to people is of the redacted view.
"""
import ast
import difflib
import json
import re
import tomllib
from dataclasses import dataclass, field

import yaml

from app.privacy.policy import SECRET_PATTERNS

PLACEHOLDER = re.compile(r"<[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)*>")
MAX_EDITS = 12
MAX_CHANGED_LINES = 200


class EditRejected(ValueError):
    """Why a proposed edit can't be used. Safe to show."""


@dataclass
class FileState:
    path: str
    real: str        # the file as it is on GitHub (never stored)
    redacted: str    # what the model saw
    new_real: str = ""
    new_redacted: str = ""
    edits: list[dict] = field(default_factory=list)


def locate(text: str, search: str) -> tuple[int, int, bool] | None:
    """Where `search` is in `text`: (start, end, exact). None unless it's found exactly once.

    Small models often quote a file with different indentation or trailing spaces. So when the
    exact text isn't there once, the quoted lines are matched ignoring leading and trailing
    whitespace, and the file's own lines are used.
    """
    if text.count(search) == 1:
        start = text.index(search)
        return start, start + len(search), True
    wanted = [line.strip() for line in search.strip("\n").splitlines()]
    while wanted and not wanted[0]:
        wanted.pop(0)
    while wanted and not wanted[-1]:
        wanted.pop()
    if not wanted:
        return None
    lines = text.splitlines(keepends=True)
    stripped = [line.strip() for line in lines]
    n = len(wanted)
    hits = [i for i in range(len(lines) - n + 1) if stripped[i:i + n] == wanted]
    if len(hits) != 1:
        return None
    start = sum(len(line) for line in lines[:hits[0]])
    region = "".join(lines[hits[0]:hits[0] + n])
    end = start + len(region.rstrip("\r\n"))
    return start, end, False


def _indent(line: str) -> str:
    return line[: len(line) - len(line.lstrip())]


def reindent(replace: str, quoted: str, region: str) -> str:
    """Give the replacement the file's indentation, line by line.

    Lines the file already has (the same text) take the file's indentation. New lines keep their
    indentation relative to the line before them, as the model wrote it: so when the model
    flattened everything ("on:" / "workflow_dispatch:" / "push:"), "push:" lands beside
    "workflow_dispatch:", and "branches:" under it.
    """
    in_file: dict[str, str] = {}
    for line in region.splitlines():
        if line.strip():
            in_file.setdefault(line.strip(), _indent(line))
    out: list[str] = []
    history: list[tuple[int, str]] = []  # (the model's indent width, the indent used) per line so far
    for line in replace.strip("\n").splitlines():
        text = line.strip()
        if not text:
            out.append("")
            continue
        width = len(_indent(line))
        if text in in_file:
            indent = in_file[text]
        elif not history:
            indent = _indent(line)
        else:
            prev_width, prev_indent = history[-1]
            if width >= prev_width:
                indent = prev_indent + " " * (width - prev_width)
            else:
                # Dedented: line up with the last line the model had at this depth.
                indent = next((used for w, used in reversed(history) if w == width), prev_indent[: max(0, len(prev_indent) - (prev_width - width))])
        history.append((width, indent))
        out.append(indent + text)
    return "\n".join(out)


def check_edit(edit: dict, file: FileState) -> tuple[str, str]:
    """The exact region of the file to replace and its replacement, or EditRejected."""
    search, replace = edit.get("search") or "", edit.get("replace")
    if not isinstance(replace, str):
        raise EditRejected(f"{file.path}: the edit has no replacement text.")
    if not search.strip():
        raise EditRejected(f"{file.path}: the edit doesn't say what to replace.")
    found = locate(file.new_redacted, search)
    if found is None:
        exact = file.new_redacted.count(search)
        raise EditRejected(f"{file.path}: the text to replace appears {exact} times in the file, not exactly once "
                           "(even ignoring indentation).")
    start, end, exact = found
    region = file.new_redacted[start:end]
    if file.new_real.count(region) != 1:
        raise EditRejected(f"{file.path}: the text to replace includes something that was redacted, so it can't be "
                           "edited safely from here.")
    if not exact:
        replace = reindent(replace, search, region)
    if PLACEHOLDER.search(replace):
        raise EditRejected(f"{file.path}: the new text contains a redaction placeholder; it would put "
                           "\"<…>\" into the real file.")
    if any(p.regex.search(replace) for p in SECRET_PATTERNS):
        raise EditRejected(f"{file.path}: the new text contains something that looks like a secret.")
    return region, replace


def apply_edits(file: FileState, edits: list[dict]) -> FileState:
    file.new_real, file.new_redacted = file.real, file.redacted
    for edit in edits:
        region, replace = check_edit(edit, file)
        file.new_real = file.new_real.replace(region, replace, 1)
        file.new_redacted = file.new_redacted.replace(region, replace, 1)
        # Stored as exact text, so re-applying when the PR is opened needs no guessing.
        file.edits.append({"search": region, "replace": replace})
    check_syntax(file.path, file.new_real)
    return file


def check_syntax(path: str, text: str) -> None:
    lower = path.lower()
    try:
        if lower.endswith(".py"):
            ast.parse(text)
        elif lower.endswith(".json"):
            json.loads(text)
        elif lower.endswith((".yml", ".yaml")):
            list(yaml.safe_load_all(text))
        elif lower.endswith(".toml"):
            tomllib.loads(text)
    except (SyntaxError, ValueError, yaml.YAMLError) as exc:
        raise EditRejected(f"{path}: after the edit the file no longer parses ({type(exc).__name__}). "
                           "The proposal was not used.")


def diff(file: FileState) -> str:
    return "".join(difflib.unified_diff(
        file.redacted.splitlines(keepends=True), file.new_redacted.splitlines(keepends=True),
        fromfile=f"a/{file.path}", tofile=f"b/{file.path}", n=3,
    ))


def changed_lines(text: str) -> int:
    return sum(1 for line in text.splitlines()
               if line.startswith(("+", "-")) and not line.startswith(("+++", "---")))


def build(files: dict[str, FileState], edits: list[dict]) -> tuple[list[FileState], str]:
    """Apply the model's edits, grouped by file. Raises EditRejected on the first unsafe one."""
    if not edits:
        raise EditRejected("No code change was proposed.")
    if len(edits) > MAX_EDITS:
        raise EditRejected(f"Too many edits ({len(edits)}); a fix here should be small.")
    by_path: dict[str, list[dict]] = {}
    for edit in edits:
        path = (edit.get("path") or "").strip().lstrip("/")
        if path not in files:
            raise EditRejected(f"{path or 'An edit'}: not one of the files the fix was drafted from.")
        by_path.setdefault(path, []).append(edit)
    done = [apply_edits(files[path], group) for path, group in by_path.items()]
    patch = "".join(diff(f) for f in done)
    if changed_lines(patch) > MAX_CHANGED_LINES:
        raise EditRejected("The change is larger than DevLens proposes automatically; make it by hand.")
    if not changed_lines(patch):
        raise EditRejected("The edits don't change anything.")
    return done, patch

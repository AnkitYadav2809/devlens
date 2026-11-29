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


def check_edit(edit: dict, file: FileState) -> None:
    search, replace = edit.get("search") or "", edit.get("replace")
    if not isinstance(replace, str):
        raise EditRejected(f"{file.path}: the edit has no replacement text.")
    if not search.strip():
        raise EditRejected(f"{file.path}: the edit doesn't say what to replace.")
    seen = file.new_redacted.count(search)
    if seen != 1:
        raise EditRejected(f"{file.path}: the text to replace appears {seen} times in the file, not exactly once.")
    if file.new_real.count(search) != 1:
        raise EditRejected(f"{file.path}: the text to replace includes something that was redacted, so it can't be "
                           "edited safely from here.")
    if PLACEHOLDER.search(replace):
        raise EditRejected(f"{file.path}: the new text contains a redaction placeholder; it would put "
                           "\"<…>\" into the real file.")
    if any(p.regex.search(replace) for p in SECRET_PATTERNS):
        raise EditRejected(f"{file.path}: the new text contains something that looks like a secret.")


def apply_edits(file: FileState, edits: list[dict]) -> FileState:
    file.new_real, file.new_redacted = file.real, file.redacted
    for edit in edits:
        check_edit(edit, file)
        file.new_real = file.new_real.replace(edit["search"], edit["replace"], 1)
        file.new_redacted = file.new_redacted.replace(edit["search"], edit["replace"], 1)
        file.edits.append({"search": edit["search"], "replace": edit["replace"]})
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

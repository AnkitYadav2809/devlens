"""Stack traces in pasted or OCR'd text: the exception, and the frames with file and line.

Used to find the exact code a trace points at (retrieval.frame_targets) and to turn a long
screenshot into a short debug question (media/screenshot.py). Deterministic, no model call.

Supports Python, JavaScript/TypeScript (Node, browsers), Java/Kotlin/Scala and Go. Text read
by OCR is noisy, so the patterns accept curly or missing quotes and stray spaces.
"""
import re
from dataclasses import dataclass, field

MAX_FRAMES = 50


@dataclass
class Frame:
    path: str
    line: int | None
    function: str | None = None
    # False for the standard library and third-party packages: the project's own code is
    # where a fix usually goes, so it's searched first.
    app: bool = True


@dataclass
class StackTrace:
    language: str
    exception: str | None = None
    message: str | None = None
    frames: list[Frame] = field(default_factory=list)

    def app_frames(self) -> list[Frame]:
        return [f for f in self.frames if f.app]


_Q = "[\"'\u201c\u201d\u2018\u2019]"  # straight or curly quotes, as OCR reads them
_PY_FRAME = re.compile(
    rf"File\s*{_Q}?(?P<path>[^\"'\u201c\u201d\u2018\u2019,\n]+?){_Q}?\s*,\s*line\s*(?P<line>\d+)(?:\s*,\s*in\s*(?P<func>[\w<>.]+))?"
)
_JS_FRAME = re.compile(
    r"\bat\s+(?:async\s+)?(?:new\s+)?(?:(?P<func>[^\s()]+(?:\s\[as\s[\w$]+\])?)\s+\()?"
    r"(?P<path>(?:file://|webpack://|https?://)?[^\s()]+?\.(?:m?[jt]sx?|cjs|vue|svelte)):(?P<line>\d+)(?::\d+)?\)?"
)
_JAVA_FRAME = re.compile(
    r"\bat\s+(?P<func>[\w$.<>]+)\s*\(\s*(?P<file>[\w$-]+\.(?:java|kt|scala|groovy))\s*:\s*(?P<line>\d+)\s*\)"
)
_GO_FRAME = re.compile(r"^\s*(?P<path>[\w./@-]+\.go):(?P<line>\d+)(?:\s+\+0x[0-9a-f]+)?\s*$", re.M)
_GO_FUNC = re.compile(r"^(?P<func>[\w./*()@-]+)\(.*\)\s*$")

_PY_EXCEPTION = re.compile(
    r"^\s*(?P<exc>[A-Za-z_][\w.]*(?:Error|Exception|Exit|Interrupt|Warning|Fault|Timeout))(?::\s*(?P<msg>.*))?$", re.M
)
_JAVA_EXCEPTION = re.compile(
    r"^\s*(?:Exception in thread \"[^\"]*\"\s+|Caused by:\s*)?"
    r"(?P<exc>(?:[a-z_][\w$]*\.)+[A-Z][\w$]*(?:Exception|Error|Throwable)|[A-Z][\w$]*(?:Exception|Error))(?::\s*(?P<msg>.*))?$",
    re.M,
)
_JS_EXCEPTION = re.compile(
    r"^\s*(?:Uncaught\s+(?:\(in promise\)\s+)?)?(?P<exc>[A-Z]\w*(?:Error|Exception))(?::\s*(?P<msg>.*))?$", re.M
)
_GO_PANIC = re.compile(r"^\s*panic:\s*(?P<msg>.*)$", re.M)

# Where library code lives. Frames here are kept but searched after the project's own.
_LIBRARY_PATH = re.compile(
    r"site-packages|dist-packages|node_modules|/usr/lib/|/usr/local/lib/|/lib/python\d|\\lib\\|<frozen|"
    r"^node:|^internal/|/go/src/|/go/pkg/mod/|^runtime/|^<anonymous>|webpack/bootstrap",
    re.I,
)
_LIBRARY_JAVA = re.compile(
    r"^(?:java|javax|jdk|sun|com\.sun|kotlin|kotlinx|scala|org\.springframework|org\.apache|org\.hibernate|"
    r"io\.netty|reactor|com\.fasterxml|org\.junit|okhttp3|retrofit2)\."
)


def _clean_path(path: str) -> str:
    path = path.strip().strip("\"'()")
    path = re.sub(r"^(?:file|webpack)://+[^/]*?(?=/)", "", path)  # file:///x, webpack://app/x
    path = re.sub(r"^https?://[^/]+", "", path)
    path = re.sub(r"^[A-Za-z]:[\\/]", "/", path)  # C:\ drive letters
    path = path.replace("\\", "/").split("?")[0]
    return re.sub(r"/{2,}", "/", path)


def _python(text: str) -> StackTrace | None:
    frames = [
        Frame(path=_clean_path(m["path"]), line=int(m["line"]), function=m["func"])
        for m in _PY_FRAME.finditer(text)
    ]
    if not frames:
        return None
    for f in frames:
        f.app = not _LIBRARY_PATH.search(f.path)
    # The exception is the last matching line after the last frame.
    tail = text[list(_PY_FRAME.finditer(text))[-1].end():]
    exc = next(reversed(list(_PY_EXCEPTION.finditer(tail))), None) or next(reversed(list(_PY_EXCEPTION.finditer(text))), None)
    return StackTrace("python", exc["exc"] if exc else None, _msg(exc), frames)


def _javascript(text: str) -> StackTrace | None:
    frames = []
    for m in _JS_FRAME.finditer(text):
        path = _clean_path(m["path"])
        frames.append(Frame(path=path, line=int(m["line"]), function=m["func"], app=not _LIBRARY_PATH.search(path)))
    if not frames:
        return None
    # The error line comes before the frames in JavaScript.
    head = text[:_JS_FRAME.search(text).start()]
    exc = next(reversed(list(_JS_EXCEPTION.finditer(head))), None) or _JS_EXCEPTION.search(text)
    return StackTrace("javascript", exc["exc"] if exc else None, _msg(exc), frames)


def _java(text: str) -> StackTrace | None:
    frames = []
    for m in _JAVA_FRAME.finditer(text):
        func, file = m["func"], m["file"]
        parts = func.split(".")
        # com.acme.pay.PaymentService.charge in PaymentService.java → com/acme/pay/PaymentService.java
        package = [p for p in parts[:-2] if p and p[0].islower()]
        path = "/".join([*package, file])
        frames.append(Frame(path=path, line=int(m["line"]), function=func, app=not _LIBRARY_JAVA.match(func)))
    if not frames:
        return None
    head = text[:_JAVA_FRAME.search(text).start()]
    # "Caused by:" names the root cause; prefer the last one.
    causes = list(_JAVA_EXCEPTION.finditer(text))
    caused_by = [m for m in causes if "Caused by" in m.group(0)]
    exc = (caused_by or list(_JAVA_EXCEPTION.finditer(head)) or causes or [None])[-1]
    return StackTrace("java", exc["exc"] if exc else None, _msg(exc), frames)


def _go(text: str) -> StackTrace | None:
    lines = text.splitlines()
    frames = []
    for i, line in enumerate(lines):
        m = _GO_FRAME.match(line)
        if not m:
            continue
        func = _GO_FUNC.match(lines[i - 1].strip()) if i else None
        path = _clean_path(m["path"])
        frames.append(Frame(path=path, line=int(m["line"]), function=func["func"] if func else None,
                            app=not _LIBRARY_PATH.search(path)))
    if not frames:
        return None
    panic = _GO_PANIC.search(text)
    return StackTrace("go", "panic" if panic else None, _msg(panic), frames)


def _msg(m: re.Match | None) -> str | None:
    if m is None:
        return None
    msg = (m.groupdict().get("msg") or "").strip()
    return msg[:300] or None


def parse(text: str) -> StackTrace | None:
    """The stack trace with the most frames in `text`, or None when there isn't one."""
    if not text:
        return None
    found = [t for t in (_python(text), _javascript(text), _java(text), _go(text)) if t]
    if not found:
        return None
    best = max(found, key=lambda t: len(t.frames))
    best.frames = best.frames[:MAX_FRAMES]
    return best


def innermost_first(trace: StackTrace) -> list[Frame]:
    """Frames nearest the error first. Python and Go print the innermost frame last."""
    return list(reversed(trace.frames)) if trace.language in ("python",) else list(trace.frames)


def frame_targets(text: str, limit: int = 3) -> list[Frame]:
    """The project-code frames worth looking up, nearest the error first."""
    trace = parse(text)
    if trace is None:
        return []
    seen, out = set(), []
    for f in innermost_first(trace):
        key = (f.path, f.line)
        if f.app and f.line and key not in seen:
            seen.add(key)
            out.append(f)
    return out[:limit]


def summarize(trace: StackTrace, max_frames: int = 8) -> str:
    """A short, readable version of the trace: the exception, then the project's frames."""
    lines = []
    if trace.exception or trace.message:
        lines.append(f"{trace.exception or 'Error'}: {trace.message}" if trace.message else trace.exception)
    frames = [f for f in innermost_first(trace) if f.app] or innermost_first(trace)
    for f in frames[:max_frames]:
        where = f"{f.path}:{f.line}" if f.line else f.path
        lines.append(f"  at {where}" + (f" in {f.function}" if f.function else ""))
    hidden = len(trace.frames) - min(len(frames), max_frames)
    if hidden > 0:
        lines.append(f"  ({hidden} more frame{'s' * (hidden != 1)}, mostly library code)")
    return "\n".join(lines)

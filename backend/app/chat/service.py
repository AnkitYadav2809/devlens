"""Project chat: retrieval-augmented answers over the project's sanitized knowledge.

Answers stream to the client, but only after each sentence has passed through the
Privacy Gateway, so nothing the model writes reaches the client or the database unscanned.
"""
import asyncio
import re
from collections.abc import AsyncIterator

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage

from app.ai.llm import chat_model, model_for
from app.ai.prompts import CHAT_SYSTEM_PROMPT
from app.knowledge.retrieval import Evidence, fit_to_context, retrieve_project_evidence
from app.privacy.service import sanitize

# OLLAMA_MODEL_CHAT, e.g. a code model.
llm = model_for("chat")
HISTORY_MESSAGES = 6
HISTORY_MESSAGE_CHARS = 1500
# Fewer passages than Debug: on CPU, reading the prompt dominates the wait for the first word.
RETRIEVAL_LIMIT = 5
MAX_DOCUMENT_TITLES = 30
CITATION_EXCERPT_CHARS = 400

# Flush at a line break or sentence end, or at a space once a sentence gets this long.
_BOUNDARY = re.compile(r"[\n]|[.!?](?=\s)")
FORCE_FLUSH_CHARS = 400
_CITATION = re.compile(r"\[(\d{1,2})\]")
# Small models don't always copy the marker exactly ("Follow-ups:", "**FOLLOW_UPS:**").
_FOLLOW_UPS = re.compile(r"(?im)^[\s*#>_-]*follow[\s_-]*ups?[*_]*\s*:")
_LIST_PREFIX = re.compile(r"^\s*(?:\d+[.)]|[-*•])\s*")
MAX_SUGGESTIONS = 3
# Used when the model doesn't suggest anything usable.
# Kept distinct from the UI's quick actions ("Explain simpler", "Next steps").
DEFAULT_SUGGESTIONS = [
    "What evidence supports this?",
    "Are there related issues in this project?",
    "What is still unclear or unresolved?",
]
# Small models drop instructions buried in a long system prompt, so repeat this one last.
# Described rather than templated: given "question 1 | question 2", small models copy it verbatim.
FOLLOW_UP_REMINDER = (
    "\n\n(After answering, add a final line that starts with FOLLOW_UPS: followed by three short, "
    "specific questions about this project that I could ask next, separated by |.)"
)
_PLACEHOLDER = re.compile(r"(?i)^(?:follow[\s_-]*up\s*)?question\s*\d*$")


class StreamSanitizer:
    """Buffers streamed model text and releases it sentence by sentence, sanitized."""

    def __init__(self) -> None:
        self._buffer = ""

    async def feed(self, text: str) -> str:
        self._buffer += text
        cut = 0
        for m in _BOUNDARY.finditer(self._buffer):
            cut = m.end()
        if not cut and len(self._buffer) > FORCE_FLUSH_CHARS:
            cut = self._buffer.rfind(" ") + 1
        if not cut:
            return ""
        ready, self._buffer = self._buffer[:cut], self._buffer[cut:]
        return await _sanitize(ready)

    async def flush(self) -> str:
        ready, self._buffer = self._buffer, ""
        return await _sanitize(ready) if ready else ""


async def _sanitize(text: str) -> str:
    return (await asyncio.to_thread(sanitize, text)).text


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + " …"


def retrieval_query(question: str, history: list[tuple[str, str]]) -> str:
    """Follow-ups like "why?" retrieve poorly alone, so include the previous question.

    Cheaper than asking the model to rewrite the question, which costs minutes on CPU.
    """
    previous = next((content for role, content in reversed(history) if role == "user"), "")
    return f"{previous}\n{question}".strip()


async def gather_sources(project_id: str, question: str, history: list[tuple[str, str]]) -> list[Evidence]:
    found = await retrieve_project_evidence(
        project_id=project_id, question=retrieval_query(question, history), limit=RETRIEVAL_LIMIT
    )
    history_text = "".join(_clip(c, HISTORY_MESSAGE_CHARS) for _, c in history[-HISTORY_MESSAGES:])
    return fit_to_context(history_text + question, found)


def build_messages(
    *,
    project_name: str,
    document_titles: list[str],
    sources: list[Evidence],
    history: list[tuple[str, str]],
    question: str,
) -> list[BaseMessage]:
    titles = ", ".join(document_titles[:MAX_DOCUMENT_TITLES]) or "none yet"
    numbered = "\n\n".join(
        f"[{i}] " + (f"({s['source_type']}: {s['title']}) " if s.get("title") else "") + s["content"]
        for i, s in enumerate(sources, start=1)
    )
    messages: list[BaseMessage] = [SystemMessage(CHAT_SYSTEM_PROMPT.format(
        project_name=project_name, document_titles=titles, sources=numbered or "(no sources)",
    ))]
    for role, content in history[-HISTORY_MESSAGES:]:
        cls = HumanMessage if role == "user" else AIMessage
        messages.append(cls(_clip(content, HISTORY_MESSAGE_CHARS)))
    # Only in the prompt: history keeps the user's question as they asked it.
    messages.append(HumanMessage(question + FOLLOW_UP_REMINDER))
    return messages


def extract_citations(answer: str, sources: list[Evidence], titles: dict[str, str]) -> list[dict]:
    """Map [n] markers to the sources they name. Markers outside the source list are ignored."""
    cited = sorted({int(n) for n in _CITATION.findall(answer) if 1 <= int(n) <= len(sources)})
    return [
        {
            "n": n,
            "document_id": sources[n - 1]["document_id"],
            "chunk_id": sources[n - 1]["chunk_id"],
            "title": titles.get(sources[n - 1]["document_id"], "Untitled"),
            "excerpt": _clip(sources[n - 1]["content"], CITATION_EXCERPT_CHARS),
        }
        for n in cited
    ]


def parse_suggestions(text: str) -> list[str]:
    parts = re.split(r"\s*\|\s*|\n+", text)
    suggestions = []
    for part in parts:
        q = _LIST_PREFIX.sub("", part).strip().strip("\"'*").strip()
        if 8 <= len(q) <= 150 and q not in suggestions and not _PLACEHOLDER.match(q):
            suggestions.append(q)
    return suggestions[:MAX_SUGGESTIONS] or DEFAULT_SUGGESTIONS


class AnswerStream:
    """Streams the sanitized answer, holding back the trailing follow-up line.

    The follow-ups arrive as the last line of the same generation (cheaper than a second
    model call on CPU) and are exposed as `suggestions` once the stream ends.
    """

    def __init__(self, messages: list[BaseMessage], model: str | None = None) -> None:
        self._messages = messages
        # Evaluations pick a model; chat uses the configured default.
        self._llm = chat_model(model) if model else llm
        self._follow_ups = ""
        self.suggestions: list[str] = []

    def _split(self, piece: str) -> str:
        if self._follow_ups:
            self._follow_ups += piece
            return ""
        m = _FOLLOW_UPS.search(piece)
        if not m:
            return piece
        self._follow_ups = piece[m.end():] or " "
        return piece[:m.start()]

    async def __aiter__(self) -> AsyncIterator[str]:
        sanitizer = StreamSanitizer()
        async for chunk in self._llm.astream(self._messages):
            if (piece := await sanitizer.feed(chunk.content)) and (text := self._split(piece)):
                yield text
        if (rest := await sanitizer.flush()) and (text := self._split(rest)):
            yield text
        self.suggestions = parse_suggestions(self._follow_ups)

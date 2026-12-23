from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Awaitable, Callable


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

MAX_MEMORY_FILES = 200
FRONTMATTER_MAX_LINES = 30
ENTRYPOINT_NAME = "MEMORY.md"
VALID_TYPES = {"user", "feedback", "project", "reference"}

FRONTMATTER_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*\n", re.DOTALL)

MEMORY_REMINDER_PREFIX = "The following relevant memories from prior conversations may help:\n"

SELECTOR_SYSTEM_PROMPT = (
    "You are selecting memories that will be useful to GCode as it processes "
    "a user's query. You will be given the user's query and a list of available "
    "memories with their IDs and descriptions.\n\n"
    "Return a list of IDs for the memories that will clearly be useful to "
    "GCode as it processes the user's query (up to 5). Only include memories "
    "that you are certain will be helpful based on their name and description.\n"
    "- If you are unsure if a memory will be useful in processing the user's "
    "query, then do not include it in your list. Be selective and discerning.\n"
    "- If there are no memories in the list that would clearly be useful, feel "
    "free to return an empty list.\n"
    "- If a list of recently-used tools is provided, do not select memories "
    "that are usage reference or API documentation for those tools (GCode is "
    "already exercising them). DO still select memories containing warnings, "
    "gotchas, or known issues about those tools — active use is exactly when "
    "those matter.\n\n"
    'Respond with valid JSON only, no markdown, in this exact shape: '
    '{"selected_memories": ["m0", "m2"]}'
)

# Type alias for the side-query selector function.
SelectorFn = Callable[[str, str], Awaitable[str]]


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------

@dataclass
class MemoryHeader:
    filename: str      # path relative to memory_dir
    file_path: str     # absolute path
    scope: str         # "user" or "project"
    mtime_ms: int      # modification time, ms since epoch
    description: str   # frontmatter description; "" if absent
    type: str          # frontmatter type; "" if unrecognized
    line: int = 0      # 1-based for a flat file entry, 0 for an entire file
    mtime_ns: int = 0


@dataclass
class RelevantMemory:
    path: str
    mtime_ms: int
    source: str = ""
    line: int = 0
    expected: str = ""
    mtime_ns: int = 0
    scope_dir: Path | None = None


# ---------------------------------------------------------------------------
# Memory age helpers
# ---------------------------------------------------------------------------

def memory_age_days(mtime_ms: int) -> int:
    """Floor-rounded days since mtime. 0 for today, 1 for yesterday, etc."""
    d = (int(time.time() * 1000) - mtime_ms) // 86_400_000
    return max(d, 0)


def memory_age(mtime_ms: int) -> str:
    """Human-readable age: 'today', 'yesterday', or 'N days ago'."""
    d = memory_age_days(mtime_ms)
    if d == 0:
        return "today"
    if d == 1:
        return "yesterday"
    return f"{d} days ago"


def memory_freshness_text(mtime_ms: int) -> str:
    """Staleness warning for memories older than 1 day. Returns '' for fresh."""
    d = memory_age_days(mtime_ms)
    if d <= 1:
        return ""
    return (
        f"This memory is {d} days old. "
        "Memories are point-in-time observations, not live state — "
        "claims about code behavior or file:line citations may be outdated. "
        "Verify against current code before asserting as fact."
    )


# ---------------------------------------------------------------------------
# Frontmatter parsing
# ---------------------------------------------------------------------------

def parse_frontmatter(content: str) -> dict[str, str]:
    """Extract name/description/type from YAML-ish frontmatter.

    Only the three known fields are read; everything else is ignored.
    Files without frontmatter return empty fields.
    """
    m = FRONTMATTER_RE.match(content)
    if not m:
        return {"name": "", "description": "", "type": ""}

    block = m.group(1)
    result: dict[str, str] = {"name": "", "description": "", "type": ""}
    for line in block.split("\n"):
        colon = line.find(":")
        if colon < 0:
            continue
        key = line[:colon].strip()
        val = line[colon + 1 :].strip()
        # Strip quotes.
        if len(val) >= 2 and (
            (val.startswith('"') and val.endswith('"'))
            or (val.startswith("'") and val.endswith("'"))
        ):
            val = val[1:-1]
        if key == "name":
            result["name"] = val
        elif key == "description":
            result["description"] = val
        elif key == "type":
            if val in VALID_TYPES:
                result["type"] = val
    return result


# ---------------------------------------------------------------------------
# Scanning
# ---------------------------------------------------------------------------

def in_memory_scope(path: Path, scope_dir: Path) -> bool:
    """Allow links inside the owning .gcode folder, including nested notes."""
    try:
        root = scope_dir.parent.resolve() / scope_dir.name
        return path.resolve().is_relative_to(root)
    except (OSError, RuntimeError):
        return False


def project_entries(path: Path) -> list[MemoryHeader]:
    """Build a live view of project memories, without a second writable index."""
    try:
        if not in_memory_scope(path, path.parent):
            return []
        mtime_ms = int(path.stat().st_mtime * 1000)
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except (OSError, UnicodeError):
        return []

    entries = []
    kind = "project"
    for number, line in enumerate(lines, 1):
        text = line.strip()
        if text.startswith("### "):
            kind = "reference" if "参考资料" in text else "project"
        elif text:
            entries.append(
                MemoryHeader(
                    filename=f"{path.name}#L{number}",
                    file_path=str(path),
                    scope="project",
                    mtime_ms=mtime_ms,
                    description=text.removeprefix("- "),
                    type=kind,
                    line=number,
                )
            )
    return entries


def scan_memory_files(memory_dir: Path, scope: str) -> list[MemoryHeader]:
    """Walk memory_dir for .md files (excluding MEMORY.md), read frontmatter
    from each, and return a header list sorted newest-first, capped at
    MAX_MEMORY_FILES.
    """
    if not memory_dir.is_dir() or not in_memory_scope(memory_dir, memory_dir.parent):
        return []

    md_files: list[Path] = []
    try:
        for fp in memory_dir.rglob("*.md"):
            if fp.is_file() and fp.name != ENTRYPOINT_NAME:
                md_files.append(fp)
    except OSError:
        return []

    results: list[MemoryHeader] = []
    for fp in md_files:
        hdr = _read_memory_header(fp, memory_dir, scope)
        if hdr is not None:
            results.append(hdr)

    # Sort newest-first.
    results.sort(key=lambda h: h.mtime_ms, reverse=True)
    if len(results) > MAX_MEMORY_FILES:
        results = results[:MAX_MEMORY_FILES]
    return results


def _read_memory_header(
    file_path: Path, memory_dir: Path, scope: str
) -> MemoryHeader | None:
    try:
        if not in_memory_scope(file_path, memory_dir.parent):
            return None
        mtime_ns = file_path.stat().st_mtime_ns
    except OSError:
        return None

    # Read first FRONTMATTER_MAX_LINES for frontmatter parsing.
    try:
        lines: list[str] = []
        with file_path.open(encoding="utf-8", errors="replace") as f:
            for i, line in enumerate(f):
                if i >= FRONTMATTER_MAX_LINES:
                    break
                lines.append(line)
        content = "".join(lines)
    except OSError:
        return None

    fm = parse_frontmatter(content)
    try:
        rel = str(file_path.relative_to(memory_dir))
    except ValueError:
        rel = file_path.name

    return MemoryHeader(
        filename=rel,
        file_path=str(file_path.absolute()),
        scope=scope,
        mtime_ms=mtime_ns // 1_000_000,
        mtime_ns=mtime_ns,
        description=fm["description"],
        type=fm["type"],
    )


# ---------------------------------------------------------------------------
# Manifest formatting
# ---------------------------------------------------------------------------

def format_memory_manifest(memories: list[MemoryHeader]) -> str:
    """Format memory headers as a text manifest for the selector prompt."""
    if not memories:
        return ""
    lines: list[str] = []
    for i, m in enumerate(memories):
        if m.line:
            lines.append(f"- m{i} [{m.type}] {m.description}")
        else:
            lines.append(f"- m{i} [{m.scope}/{m.type}] {m.filename}: {m.description}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Find relevant memories
# ---------------------------------------------------------------------------

async def find_relevant_memories(
    query: str,
    user_mem_dir: Path | None,
    project_mem_dir: Path | None,
    recent_tools: list[str] | None,
    already_surfaced: set[str] | None,
    selector: SelectorFn,
) -> list[RelevantMemory]:
    """Scan both dirs, filter already-surfaced, ask selector to pick up to 5
    relevant IDs, and return the corresponding paths + mtimes.

    Selector failures are silent — recall is best-effort and must never block
    the main conversation.
    """
    all_headers: list[MemoryHeader] = []
    if user_mem_dir is not None:
        all_headers.extend(scan_memory_files(user_mem_dir, "user"))
    if project_mem_dir is not None:
        all_headers.extend(scan_memory_files(project_mem_dir, "project"))
        all_headers.extend(project_entries(project_mem_dir.parent / "memories.md"))

    surfaced = already_surfaced or set()
    candidates = [m for m in all_headers if m.file_path not in surfaced]
    if not candidates:
        return []

    selected_ids = await _select_relevant_memories(
        query, candidates, recent_tools, selector
    )

    # Older selectors may return a relative filename. Only use unambiguous ones.
    by_key: dict[str, MemoryHeader | None] = {}
    for i, candidate in enumerate(candidates):
        by_key[f"m{i}"] = candidate
        if not candidate.line:
            by_key[candidate.filename] = None if candidate.filename in by_key else candidate
    result: list[RelevantMemory] = []
    for key in dict.fromkeys(selected_ids):
        m = by_key.get(key)
        if m is None:
            continue
        source = f"{m.scope}/{m.filename}" if m.line else f"{m.scope}/memory/{m.filename}"
        directory = user_mem_dir if m.scope == "user" else project_mem_dir
        result.append(
            RelevantMemory(
                path=m.file_path,
                mtime_ms=m.mtime_ms,
                source=source,
                line=m.line,
                expected=m.description,
                mtime_ns=m.mtime_ns,
                scope_dir=directory.parent if directory else None,
            )
        )
        if len(result) == 5:
            break
    return result


async def _select_relevant_memories(
    query: str,
    memories: list[MemoryHeader],
    recent_tools: list[str] | None,
    selector: SelectorFn,
) -> list[str]:
    """Format manifest, call selector, parse JSON, return selected IDs."""
    manifest = format_memory_manifest(memories)

    tools_section = ""
    if recent_tools:
        tools_section = "\n\nRecently used tools: " + ", ".join(recent_tools)

    user_message = f"Query: {query}\n\nAvailable memories:\n{manifest}{tools_section}"

    try:
        raw = await selector(SELECTOR_SYSTEM_PROMPT, user_message)
    except Exception:
        return []

    clean = _extract_json_object(raw)
    if not clean:
        return []

    try:
        parsed = json.loads(clean)
        arr = parsed.get("selected_memories", [])
        if not isinstance(arr, list):
            return []
        return [f for f in arr if isinstance(f, str)]
    except (json.JSONDecodeError, AttributeError):
        return []


def _extract_json_object(raw: str) -> str:
    """Return the first {...} substring found in raw. Tolerates markdown
    fences or prose around the JSON.
    """
    trimmed = raw.strip()
    if trimmed.startswith("{"):
        return trimmed
    start = trimmed.find("{")
    if start < 0:
        return ""
    end = trimmed.rfind("}")
    if end < start:
        return ""
    return trimmed[start : end + 1]


# ---------------------------------------------------------------------------
# Reminder rendering
# ---------------------------------------------------------------------------

def render_reminder(memories: list[RelevantMemory], resident: str = "") -> str:
    """Read selected sources, skipping stale line references and duplicate bodies."""
    seen = {line.strip().removeprefix("- ") for line in resident.splitlines()}
    parts = []
    flat_files: dict[str, list[str]] = {}
    for mem in memories:
        try:
            path = Path(mem.path)
            if mem.scope_dir and not in_memory_scope(path, mem.scope_dir):
                continue
            if mem.line:
                if mem.path not in flat_files:
                    flat_files[mem.path] = path.read_text(encoding="utf-8-sig").splitlines()
                content = flat_files[mem.path][mem.line - 1].strip().removeprefix("- ")
                if content != mem.expected:
                    continue
            else:
                if mem.mtime_ns and path.stat().st_mtime_ns != mem.mtime_ns:
                    continue
                content = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError, IndexError):
            continue
        body = FRONTMATTER_RE.sub("", content).strip().removeprefix("- ")
        if not body or body in seen:
            continue
        seen.add(body)
        source = mem.source or path.name
        parts.append(f"## Memory: {source} (saved {memory_age(mem.mtime_ms)})\n")
        note = memory_freshness_text(mem.mtime_ms)
        if note:
            parts.append(note + "\n")
        parts.append(content + "\n\n---\n")
    if not parts:
        return ""
    return MEMORY_REMINDER_PREFIX + "\n" + "\n".join(parts)

"""Parse generic JSONL/Markdown agent logs and produce privacy-safe audits.

Supported JSONL records are deliberately vendor-neutral.  A record may contain
``role``/``type``, ``content``/``message``/``text`` (string or content blocks),
``tool``/``tool_name``/``tool_calls`` and an optional ``tokens`` count.  Content
blocks with ``type == "tool_use"`` are counted as tool calls.

The audit never includes raw transcript text or matched secret values in its
report; only counts, tool names, filenames and pattern labels are emitted.
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable

SECRET_PATTERNS = [
    re.compile(r"(?i)(api[_-]?key|secret|token|password)\s*[:=]\s*[\"']?[A-Za-z0-9_\-]{12,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"ghp_[A-Za-z0-9]{20,}"),
]

SESSION_SUFFIXES = {".jsonl", ".md", ".markdown"}
CONTEXT_SUFFIXES = {".md", ".markdown", ".json", ".yaml", ".yml"}
PROMPT_ROLES = {"user", "system", "developer"}


@dataclass
class SessionRecord:
    role: str = "unknown"
    text: str = ""
    tools: list[str] = field(default_factory=list)
    tokens_reported: int = 0
    tokens_estimated: int = 0


@dataclass
class Session:
    source: Path
    agent: str
    title: str
    records: list[SessionRecord] = field(default_factory=list)
    invalid_lines: int = 0


def _is_cjk(char: str) -> bool:
    code = ord(char)
    return (
        0x3400 <= code <= 0x4DBF
        or 0x4E00 <= code <= 0x9FFF
        or 0xF900 <= code <= 0xFAFF
        or 0x20000 <= code <= 0x2FA1F
    )


def estimate_tokens(text: str) -> int:
    """Conservative heuristic: one token per CJK character, ~4 ASCII chars/token."""
    if not text:
        return 0
    cjk = sum(1 for char in text if _is_cjk(char))
    other = len(text) - cjk
    return cjk + math.ceil(other / 4)


def _block_text_and_tools(block: Any) -> tuple[str, list[str]]:
    if isinstance(block, str):
        return block, []
    if not isinstance(block, dict):
        return str(block), []
    tools: list[str] = []
    block_type = str(block.get("type", "")).lower()
    if block_type in {"tool_use", "tool_call"} or block.get("tool"):
        name = block.get("name") or block.get("tool") or block.get("tool_name")
        if name:
            tools.append(str(name))
    text_parts: list[str] = []
    for key in ("text", "content", "message"):
        value = block.get(key)
        if isinstance(value, str):
            text_parts.append(value)
        elif isinstance(value, list):
            nested_text, nested_tools = _content_text_and_tools(value)
            text_parts.extend(nested_text)
            tools.extend(nested_tools)
    if "input" in block and block["input"] is not None:
        try:
            text_parts.append(json.dumps(block["input"], ensure_ascii=False, sort_keys=True))
        except (TypeError, ValueError):
            text_parts.append(str(block["input"]))
    return " ".join(part for part in text_parts if part), tools


def _content_text_and_tools(content: Any) -> tuple[list[str], list[str]]:
    text_parts: list[str] = []
    tools: list[str] = []
    if isinstance(content, list):
        for block in content:
            text, block_tools = _block_text_and_tools(block)
            if text:
                text_parts.append(text)
            tools.extend(block_tools)
    elif isinstance(content, dict):
        text, block_tools = _block_text_and_tools(content)
        if text:
            text_parts.append(text)
        tools.extend(block_tools)
    elif content is not None:
        text_parts.append(str(content))
    return text_parts, tools


def _reported_tokens(raw: dict) -> int:
    candidates = [raw.get("tokens"), raw.get("token_count")]
    usage = raw.get("usage")
    if isinstance(usage, dict):
        candidates.extend([usage.get("total_tokens"), usage.get("output_tokens")])
    for value in candidates:
        if value is None:
            continue
        try:
            number = int(value)
        except (TypeError, ValueError):
            continue
        if number > 0:
            return number
    return 0


def parse_record(raw: dict) -> SessionRecord:
    """Normalize one raw JSON object into a SessionRecord."""
    role = str(raw.get("role") or raw.get("type") or raw.get("author") or raw.get("sender") or "unknown")
    text_parts: list[str] = []
    tools: list[str] = []

    for key in ("content", "message", "text"):
        if key not in raw or raw[key] is None:
            continue
        value = raw[key]
        if isinstance(value, (list, dict)):
            parts, found_tools = _content_text_and_tools(value)
            text_parts.extend(parts)
            tools.extend(found_tools)
        else:
            text_parts.append(str(value))
        break  # prefer the first present body field, do not triple-count aliases

    for key in ("tool", "tool_name", "name"):
        value = raw.get(key)
        if value and key != "name" or (key == "name" and role in {"tool", "tool_call"} and value):
            tools.append(str(value))

    raw_tool_calls = raw.get("tool_calls")
    if isinstance(raw_tool_calls, list):
        for call in raw_tool_calls:
            if isinstance(call, dict):
                function = call.get("function")
                if isinstance(function, dict) and function.get("name"):
                    tools.append(str(function["name"]))
                elif call.get("name"):
                    tools.append(str(call["name"]))

    text = " ".join(part for part in text_parts if part)
    reported = _reported_tokens(raw)
    return SessionRecord(
        role=role,
        text=text,
        tools=tools,
        tokens_reported=reported,
        tokens_estimated=0 if reported else estimate_tokens(text),
    )


def detect_suspicious(text: str) -> list[str]:
    """Return pattern labels only; matched values are never returned."""
    return [f"pattern-{index + 1}" for index, pattern in enumerate(SECRET_PATTERNS) if pattern.search(text)]


def parse_jsonl(path: Path) -> Session:
    messages: list[SessionRecord] = []
    agent = ""
    title = path.stem
    invalid = 0
    text = path.read_text(encoding="utf-8", errors="replace")
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            invalid += 1
            continue
        if not isinstance(obj, dict):
            invalid += 1
            continue
        if obj.get("agent") and not agent:
            agent = str(obj["agent"])
        elif obj.get("model") and not agent:
            agent = str(obj["model"])
        if obj.get("title") and title == path.stem:
            title = str(obj["title"])
        messages.append(parse_record(obj))
    return Session(
        source=path,
        agent=agent or "unknown",
        title=title,
        records=messages,
        invalid_lines=invalid,
    )


def parse_markdown(path: Path) -> Session:
    messages: list[SessionRecord] = []
    title = path.stem
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        stripped = line.strip()
        if line.startswith("# ") and title == path.stem:
            title = line[2:].strip()
            continue
        if stripped:
            messages.append(
                SessionRecord(role="note", text=stripped, tokens_estimated=estimate_tokens(stripped))
            )
    return Session(source=path, agent="markdown", title=title, records=messages)


def parse_session_file(path: Path) -> Session:
    if path.suffix.lower() == ".jsonl":
        return parse_jsonl(path)
    return parse_markdown(path)


def scan_sessions(path: Path) -> list[Session]:
    """Return parsed sessions from one log file or a directory tree."""
    path = Path(path)
    if path.is_file():
        return [parse_session_file(path)]
    files = sorted(
        item
        for item in path.rglob("*")
        if item.is_file() and item.suffix.lower() in SESSION_SUFFIXES
    )
    return [parse_session_file(item) for item in files]


def analyze_session(session: Session, context_window: int = 128_000) -> dict:
    if context_window <= 0:
        raise ValueError("context_window must be positive")
    by_role: dict[str, int] = {}
    tool_calls: dict[str, int] = {}
    messages = 0
    prompts = 0
    user_prompts = 0
    tokens_reported = 0
    tokens_estimated = 0
    suspicious_hits: list[dict] = []

    for record in session.records:
        by_role[record.role] = by_role.get(record.role, 0) + 1
        if record.text or record.tools:
            messages += 1
        if record.text and record.role.lower() in PROMPT_ROLES:
            prompts += 1
            if record.role.lower() == "user":
                user_prompts += 1
        for tool in record.tools:
            tool_calls[tool] = tool_calls.get(tool, 0) + 1
        tokens_reported += record.tokens_reported
        tokens_estimated += record.tokens_estimated
        patterns = detect_suspicious(record.text)
        if patterns:
            suspicious_hits.append(
                {"role": record.role, "tools": sorted(set(record.tools)), "patterns": patterns}
            )

    tokens_total = tokens_reported + tokens_estimated
    return {
        "source": str(session.source),
        "title": session.title,
        "agent": session.agent,
        "records": len(session.records),
        "invalid_lines": session.invalid_lines,
        "messages": messages,
        "prompts": prompts,
        "user_prompts": user_prompts,
        "by_role": dict(sorted(by_role.items())),
        "tool_calls": dict(sorted(tool_calls.items())),
        "tool_call_total": sum(tool_calls.values()),
        "tokens_reported": tokens_reported,
        "tokens_estimated": tokens_estimated,
        "tokens_total": tokens_total,
        "context_window": context_window,
        "context_utilization": round(tokens_total / context_window, 4) if context_window else 0.0,
        "suspicious_hits": suspicious_hits,
        "suspicious_hit_count": len(suspicious_hits),
    }


def _count_entries(text: str, suffix: str) -> int:
    if suffix in {".md", ".markdown"}:
        return sum(
            1
            for line in text.splitlines()
            if re.match(r"^#{1,4}\s", line) or re.match(r"^[-*]\s", line)
        )
    if suffix in {".yaml", ".yml"}:
        return sum(1 for line in text.splitlines() if re.match(r"^[A-Za-z0-9_-]+:\s", line))
    if suffix == ".json":
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            return 0
        return len(data) if isinstance(data, dict) else 0
    return 0


def analyze_context_file(path: Path) -> dict:
    text = path.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    non_empty = [line.strip() for line in lines if line.strip()]
    counts: dict[str, int] = {}
    for line in non_empty:
        counts[line] = counts.get(line, 0) + 1
    duplicates = sum(count - 1 for count in counts.values() if count > 1)
    return {
        "path": path.name,
        "bytes": len(text.encode("utf-8")),
        "lines": len(lines),
        "entries": _count_entries(text, path.suffix.lower()),
        "duplicate_lines": duplicates,
        "duplicate_ratio": round(duplicates / len(non_empty), 2) if non_empty else 0.0,
    }


def grade_context(reports: list[dict]) -> dict:
    total_bytes = sum(item["bytes"] for item in reports)
    total_duplicates = sum(item["duplicate_lines"] for item in reports)
    if total_bytes > 8000 or total_duplicates > 10:
        rating = "bloated"
    elif total_bytes > 3000 or total_duplicates > 4:
        rating = "moderate"
    else:
        rating = "compact"
    suggestions: list[str] = []
    if total_bytes > 3000:
        suggestions.append("Split long prompt documents into focused skill files.")
    if total_duplicates > 4:
        suggestions.append("Remove repeated boilerplate lines across configuration files.")
    return {
        "rating": rating,
        "total_bytes": total_bytes,
        "duplicate_lines": total_duplicates,
        "suggestions": suggestions,
    }


def collect_context_files(path: Path) -> list[Path]:
    path = Path(path)
    if path.is_file():
        if path.suffix.lower() in CONTEXT_SUFFIXES and path.suffix.lower() != ".jsonl":
            return [path]
        return []
    return sorted(
        item
        for item in path.iterdir()
        if item.is_file() and item.suffix.lower() in CONTEXT_SUFFIXES
    )


def analyze_path(path: Path, context_window: int = 128_000) -> dict:
    """Audit sessions and context bloat under a file or directory."""
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(path)
    sessions = scan_sessions(path)
    session_reports = [analyze_session(session, context_window) for session in sessions]

    tool_calls: dict[str, int] = {}
    for report in session_reports:
        for name, count in report["tool_calls"].items():
            tool_calls[name] = tool_calls.get(name, 0) + count

    context_files = [analyze_context_file(item) for item in collect_context_files(path)]
    total_tokens = sum(item["tokens_total"] for item in session_reports)
    total_reported = sum(item["tokens_reported"] for item in session_reports)
    total_estimated = sum(item["tokens_estimated"] for item in session_reports)
    total_messages = sum(item["messages"] for item in session_reports)
    total_prompts = sum(item["prompts"] for item in session_reports)
    total_user_prompts = sum(item["user_prompts"] for item in session_reports)
    total_tool_calls = sum(item["tool_call_total"] for item in session_reports)
    suspicious = sum(item["suspicious_hit_count"] for item in session_reports)
    max_utilization = max((item["context_utilization"] for item in session_reports), default=0.0)
    return {
        "path": str(path),
        "context_window": context_window,
        "summary": {
            "sessions": len(session_reports),
            "records": sum(item["records"] for item in session_reports),
            "messages": total_messages,
            "prompts": total_prompts,
            "user_prompts": total_user_prompts,
            "tool_calls": total_tool_calls,
            "tokens_reported": total_reported,
            "tokens_estimated": total_estimated,
            "tokens_total": total_tokens,
            "avg_tokens_per_session": round(total_tokens / len(session_reports), 1) if session_reports else 0,
            "context_utilization": round(total_tokens / context_window, 4) if context_window else 0.0,
            "max_session_utilization": max_utilization,
            "suspicious_hits": suspicious,
        },
        "tools": dict(sorted(tool_calls.items())),
        "sessions": session_reports,
        "context_files": context_files,
        "context_grade": grade_context(context_files),
    }


def render_text(report: dict) -> str:
    summary = report["summary"]
    grade = report["context_grade"]
    tools = ", ".join(f"{name}={count}" for name, count in report["tools"].items()) or "none"
    lines = [
        "Agent Session Audit",
        f"Sessions: {summary['sessions']} | Records: {summary['records']} | "
        f"Messages: {summary['messages']} | Prompts: {summary['prompts']} "
        f"(user {summary['user_prompts']})",
        f"Tool calls: {summary['tool_calls']} | Tools: {tools}",
        f"Tokens: {summary['tokens_total']} (reported {summary['tokens_reported']}, "
        f"estimated {summary['tokens_estimated']}) | window {report['context_window']} | "
        f"volume/window {summary['context_utilization'] * 100:.1f}% | "
        f"max session {summary['max_session_utilization'] * 100:.1f}%",
        f"Suspicious pattern hits: {summary['suspicious_hits']}",
        f"Context files: {len(report['context_files'])} | grade={grade['rating']} | "
        f"bytes={grade['total_bytes']} | duplicate lines={grade['duplicate_lines']}",
    ]
    for session in report["sessions"]:
        lines.append(
            f"- {Path(session['source']).name}: {session['agent']} | {session['title']} | "
            f"messages={session['messages']} tools={session['tool_call_total']} "
            f"tokens={session['tokens_total']}"
        )
    for item in report["context_files"]:
        lines.append(
            f"  context {item['path']}: entries={item['entries']} bytes={item['bytes']} "
            f"duplicate_lines={item['duplicate_lines']}"
        )
    for suggestion in grade["suggestions"]:
        lines.append(f"  suggestion: {suggestion}")
    return "\n".join(lines)


def render_markdown(report: dict) -> str:
    summary = report["summary"]
    lines = [
        "# Agent Session Audit Report",
        "",
        f"- Path: `{report['path']}`",
        f"- Sessions: {summary['sessions']}",
        f"- Records: {summary['records']}",
        f"- Messages: {summary['messages']}",
        f"- Prompts: {summary['prompts']} (user {summary['user_prompts']})",
        f"- Tool calls: {summary['tool_calls']}",
        f"- Tokens: {summary['tokens_total']} (reported {summary['tokens_reported']}, estimated {summary['tokens_estimated']})",
        f"- Context window: {report['context_window']}",
        f"- Cumulative token volume / window: {summary['context_utilization'] * 100:.1f}%",
        f"- Max single-session utilization: {summary['max_session_utilization'] * 100:.1f}%",
        f"- Suspicious pattern hits: {summary['suspicious_hits']}",
        f"- Context bloat grade: {report['context_grade']['rating']}",
        "",
        "## Sessions",
        "",
        "| File | Agent | Title | Messages | Tools | Tokens | Utilization |",
        "|---|---|---|---:|---:|---:|---:|",
    ]
    for session in report["sessions"]:
        lines.append(
            f"| `{Path(session['source']).name}` | {session['agent']} | {session['title']} | "
            f"{session['messages']} | {session['tool_call_total']} | {session['tokens_total']} | "
            f"{session['context_utilization'] * 100:.1f}% |"
        )
    lines.extend(["", "## Context Files", ""])
    if report["context_files"]:
        lines.extend(
            [
                "| File | Entries | Bytes | Duplicate lines |",
                "|---|---:|---:|---:|",
            ]
        )
        for item in report["context_files"]:
            lines.append(
                f"| `{item['path']}` | {item['entries']} | {item['bytes']} | {item['duplicate_lines']} |"
            )
    else:
        lines.append("No context files found.")
    return "\n".join(lines) + "\n"


def write_report(report: dict, path: Path) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.suffix.lower() in {".md", ".markdown"}:
        path.write_text(render_markdown(report), encoding="utf-8")
    else:
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from click.testing import CliRunner

from agent_session_audit.cli import main
from agent_session_audit.core import (
    analyze_context_file,
    analyze_path,
    analyze_session,
    detect_suspicious,
    estimate_tokens,
    grade_context,
    parse_record,
    parse_session_file,
    render_markdown,
    scan_sessions,
)

ROOT = Path(__file__).resolve().parents[1]


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in rows), encoding="utf-8")


def make_session_dir(tmp_path: Path) -> Path:
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    write_jsonl(
        sessions / "claude.jsonl",
        [
            {"agent": "claude-code", "title": "Fix login bug", "role": "user", "content": "Fix the login bug", "tokens": 12},
            {
                "role": "assistant",
                "content": [
                    {"type": "text", "text": "I will inspect auth.py"},
                    {"type": "tool_use", "name": "read_file", "input": {"path": "auth.py"}},
                ],
                "tokens": 30,
            },
            {"role": "tool", "tool": "read_file", "content": "auth.py", "tokens": 8},
            {"role": "assistant", "message": "Done", "tokens": 10},
        ],
    )
    (sessions / "notes.md").write_text(
        "# Release checklist\n\n- run tests\n- update changelog\n", encoding="utf-8"
    )
    (sessions / "CLAUDE.md").write_text(
        "# Prompt rules\n\n- rule one\n- rule one\n", encoding="utf-8"
    )
    (sessions / "ignored.txt").write_text("not a session", encoding="utf-8")
    return sessions


def test_parse_record_top_level_and_content_blocks():
    top = parse_record({"role": "tool", "tool": "shell", "content": "ls", "tokens": 3})
    assert top.tools == ["shell"]
    assert top.tokens_reported == 3
    assert top.tokens_estimated == 0

    nested = parse_record(
        {
            "role": "assistant",
            "content": [
                {"type": "text", "text": "checking"},
                {"type": "tool_use", "name": "read_file", "input": {"path": "a.py"}},
            ],
        }
    )
    assert nested.tools == ["read_file"]
    assert "checking" in nested.text
    assert nested.tokens_estimated > 0


def test_parse_record_tool_calls_usage_and_aliases():
    record = parse_record(
        {
            "type": "assistant",
            "message": "running",
            "tool_calls": [{"function": {"name": "search"}}],
            "usage": {"total_tokens": 42},
        }
    )
    assert record.role == "assistant"
    assert record.tools == ["search"]
    assert record.tokens_reported == 42


def test_estimate_tokens_cjk_and_ascii():
    assert estimate_tokens("") == 0
    assert estimate_tokens("hello") == 2
    assert estimate_tokens("你好") == 2
    assert estimate_tokens("hello你好") >= 4


def test_detect_suspicious_labels_without_values():
    hits = detect_suspicious('api_key: "abcdefghijklmnop1234"')
    assert hits == ["pattern-1"]
    assert "abcdefghijklmnop1234" not in " ".join(hits)
    assert detect_suspicious("-----BEGIN RSA PRIVATE KEY-----") == ["pattern-2"]
    assert detect_suspicious("ghp_" + "a" * 24) == ["pattern-3"]


def test_parse_jsonl_and_markdown(tmp_path: Path):
    jsonl = tmp_path / "one.jsonl"
    write_jsonl(
        jsonl,
        [
            {"agent": "codex", "title": "Refactor parser", "role": "user", "content": "fix parser"},
            {"role": "assistant", "content": "done"},
        ],
    )
    session = parse_session_file(jsonl)
    assert session.agent == "codex"
    assert session.title == "Refactor parser"
    assert len(session.records) == 2

    md = tmp_path / "notes.md"
    md.write_text("# Notes\n- item one\n- item two\n", encoding="utf-8")
    session = parse_session_file(md)
    assert session.agent == "markdown"
    assert session.title == "Notes"
    assert len(session.records) == 2


def test_parse_jsonl_counts_invalid_lines(tmp_path: Path):
    path = tmp_path / "bad.jsonl"
    path.write_text('{"role":"user","content":"ok"}\nnot json\n', encoding="utf-8")
    session = parse_session_file(path)
    assert len(session.records) == 1
    assert session.invalid_lines == 1


def test_analyze_session_counts_prompts_tools_and_tokens(tmp_path: Path):
    path = tmp_path / "s.jsonl"
    write_jsonl(
        path,
        [
            {"role": "system", "content": "You are a helper", "tokens": 20},
            {"role": "user", "content": "Fix bug", "tokens": 10},
            {"role": "tool", "tool": "read_file", "content": "a.py", "tokens": 5},
            {"role": "assistant", "content": [{"type": "tool_use", "name": "read_file", "input": {}}], "tokens": 7},
        ],
    )
    report = analyze_session(parse_session_file(path), context_window=100)
    assert report["records"] == 4
    assert report["prompts"] == 2
    assert report["user_prompts"] == 1
    assert report["tool_calls"] == {"read_file": 2}
    assert report["tool_call_total"] == 2
    assert report["tokens_reported"] == 42
    assert report["context_utilization"] == 0.42


def test_analyze_session_estimates_missing_tokens(tmp_path: Path):
    path = tmp_path / "s.jsonl"
    write_jsonl(path, [{"role": "user", "content": "abcdefgh"}])
    report = analyze_session(parse_session_file(path), context_window=100)
    assert report["tokens_reported"] == 0
    assert report["tokens_estimated"] == 2
    assert report["tokens_total"] == 2


def test_scan_sessions_recursive_and_ignores_other_suffixes(tmp_path: Path):
    make_session_dir(tmp_path)
    (tmp_path / "nested").mkdir()
    write_jsonl(tmp_path / "nested" / "more.jsonl", [{"role": "user", "content": "hi"}])
    sessions = scan_sessions(tmp_path)
    assert len(sessions) == 4
    assert all(session.source.suffix in {".jsonl", ".md"} for session in sessions)


def test_analyze_path_aggregates_sessions_and_context(tmp_path: Path):
    sessions = make_session_dir(tmp_path)
    report = analyze_path(sessions, context_window=1000)
    summary = report["summary"]
    assert summary["sessions"] == 3
    assert summary["tool_calls"] == 2
    assert summary["prompts"] == 1
    assert summary["tokens_reported"] == 60
    assert summary["tokens_total"] > 60
    assert report["tools"]["read_file"] == 2
    assert summary["context_utilization"] > 0
    assert len(report["context_files"]) == 2
    assert report["context_grade"]["rating"] in {"compact", "moderate", "bloated"}


def test_suspicious_hits_are_counted_not_exposed(tmp_path: Path):
    path = tmp_path / "secret.jsonl"
    secret = "abcdefghijklmnop1234"
    write_jsonl(path, [{"role": "user", "content": f'api_key: "{secret}"'}])
    report = analyze_path(path)
    assert report["summary"]["suspicious_hits"] == 1
    serialized = json.dumps(report, ensure_ascii=False)
    assert secret not in serialized


def test_context_file_analysis_and_grading(tmp_path: Path):
    file = tmp_path / "CLAUDE.md"
    file.write_text("# Title\n\n## Detail\n\n- Point\n- Point\n\n- Point\n", encoding="utf-8")
    report = analyze_context_file(file)
    assert report["lines"] == 8
    assert report["entries"] == 5
    assert report["duplicate_lines"] == 2
    assert report["duplicate_ratio"] > 0

    bloated = tmp_path / "mcp.yaml"
    bloated.write_text("tool: x\n" * 12, encoding="utf-8")
    grade = grade_context([analyze_context_file(bloated)])
    assert grade["rating"] == "bloated"
    assert grade["suggestions"]


def test_json_context_entries(tmp_path: Path):
    file = tmp_path / "mcp.json"
    file.write_text(json.dumps({"server": "demo", "tool": "search"}), encoding="utf-8")
    report = analyze_context_file(file)
    assert report["entries"] == 2


def test_render_text_and_markdown(tmp_path: Path):
    report = analyze_path(make_session_dir(tmp_path), context_window=1000)
    text = render_markdown(report)
    assert "# Agent Session Audit Report" in text
    assert "## Sessions" in text
    assert "read_file" not in text or "Tools" in text


def test_cli_audit_text_and_report_files(tmp_path: Path):
    sessions = make_session_dir(tmp_path)
    json_report = tmp_path / "audit.json"
    md_report = tmp_path / "audit.md"
    runner = CliRunner()
    result = runner.invoke(
        main, ["audit", str(sessions), "--context-window", "1000", "--report", str(json_report)]
    )
    assert result.exit_code == 0, result.output
    assert "Agent Session Audit" in result.output
    assert "Tool calls: 2" in result.output
    payload = json.loads(json_report.read_text(encoding="utf-8"))
    assert payload["summary"]["sessions"] == 3

    result = runner.invoke(main, ["audit", str(sessions), "--report", str(md_report)])
    assert result.exit_code == 0, result.output
    assert "# Agent Session Audit Report" in md_report.read_text(encoding="utf-8")


def test_cli_audit_json(tmp_path: Path):
    sessions = make_session_dir(tmp_path)
    result = CliRunner().invoke(main, ["audit", str(sessions), "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["summary"]["sessions"] == 3


def test_cli_list_does_not_print_transcript(tmp_path: Path):
    sessions = make_session_dir(tmp_path)
    result = CliRunner().invoke(main, ["list", str(sessions)])
    assert result.exit_code == 0, result.output
    assert "Fix login bug" in result.output
    assert "Fix the login bug" not in result.output


def test_cli_empty_directory(tmp_path: Path):
    result = CliRunner().invoke(main, ["audit", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert "Sessions: 0" in result.output


def test_help_and_module_entry():
    result = CliRunner().invoke(main, ["--help"])
    assert result.exit_code == 0
    assert "audit" in result.output.lower()
    run = subprocess.run(
        [sys.executable, "-W", "error::RuntimeWarning", "-m", "agent_session_audit", "--help"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert run.returncode == 0, run.stderr
    assert "audit" in run.stdout.lower()

"""Command-line interface for agent-session-audit."""
from __future__ import annotations

import json
from pathlib import Path

import click

from .core import analyze_path, render_text, scan_sessions, write_report


@click.group()
def main() -> None:
    """Audit local AI agent sessions for tools, prompts and context usage."""


@main.command("audit")
@click.argument("path", type=click.Path(exists=True, path_type=Path))
@click.option(
    "--context-window",
    type=click.IntRange(min=1),
    default=128_000,
    show_default=True,
    help="Context window size used for utilization ratios.",
)
@click.option("--json", "as_json", is_flag=True, help="Print JSON instead of text.")
@click.option(
    "--report",
    "report_path",
    type=click.Path(path_type=Path),
    default=None,
    help="Write a report (.json or .md).",
)
def audit_command(path: Path, context_window: int, as_json: bool, report_path: Path | None) -> None:
    """Audit one session file or a directory of session/context files."""
    try:
        report = analyze_path(path, context_window=context_window)
        if report_path is not None:
            write_report(report, report_path)
    except OSError as exc:
        raise click.ClickException(str(exc)) from exc
    if as_json:
        click.echo(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        click.echo(render_text(report))


@main.command("list")
@click.argument("path", type=click.Path(exists=True, path_type=Path))
def list_command(path: Path) -> None:
    """List discovered sessions without printing transcript contents."""
    sessions = scan_sessions(path)
    if not sessions:
        click.echo("No session logs found.")
        return
    for index, session in enumerate(sessions):
        click.echo(
            f"[{index}] {session.agent} | {session.title} | "
            f"records={len(session.records)} | {session.source.name}"
        )


if __name__ == "__main__":  # pragma: no cover
    main()

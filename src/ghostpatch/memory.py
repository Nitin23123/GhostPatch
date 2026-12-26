"""Repo memory: what GhostPatch knows about a project before it starts.

Two sources, both plain Markdown:
- `GHOSTPATCH.md` at the repository root: written by the team, committed, shared.
- `.ghostpatch/memory.md`: facts the agent learned itself with the `remember` tool, such as
  how to run the tests or a convention it discovered. Kept local and short.

Notes are read at the start of every later run, and anyone can write a GitHub issue. So a note
saved while working on one waits in `.ghostpatch/memory-pending.md`, which no run reads, until
you approve it (`ghostpatch memory --approve`, or the dashboard's Setup view).
"""

from __future__ import annotations

import time
from pathlib import Path

TEAM_FILE = "GHOSTPATCH.md"
LEARNED_FILE = Path(".ghostpatch") / "memory.md"
PENDING_FILE = Path(".ghostpatch") / "memory-pending.md"
MAX_NOTES = 40
MAX_NOTE_CHARS = 300
MAX_PROMPT_CHARS = 5000


def learned_path(repo: Path) -> Path:
    return repo / LEARNED_FILE


def learned_notes(repo: Path) -> list[str]:
    return _notes(learned_path(repo))


def pending_notes(repo: Path) -> list[str]:
    """Notes from GitHub issues that wait for your approval. No run reads them."""
    return _notes(repo / PENDING_FILE)


def _notes(path: Path) -> list[str]:
    if not path.is_file():
        return []
    return [line[2:].strip() for line in path.read_text(encoding="utf-8").splitlines() if line.startswith("- ")]


def remember(repo: Path, note: str) -> str:
    """Add a note (deduplicated, oldest dropped past MAX_NOTES). Returns what was stored."""
    note = " ".join(note.split())[:MAX_NOTE_CHARS]
    if not note:
        raise ValueError("The note is empty.")
    notes = [n for n in learned_notes(repo) if n.lower() != note.lower()]
    _save(learned_path(repo), [*notes, note], "What GhostPatch learned about this project")
    return note


def suggest(repo: Path, note: str) -> str:
    """Keep a note for the user to approve. Returns what was stored."""
    note = " ".join(note.split())[:MAX_NOTE_CHARS]
    if not note:
        raise ValueError("The note is empty.")
    pending = pending_notes(repo)
    if note.lower() not in {n.lower() for n in [*pending, *learned_notes(repo)]}:
        _save(repo / PENDING_FILE, [*pending, note], "Notes from GitHub issues, waiting for your approval")
    return note


def decide(repo: Path, approve: bool, note: str | None = None) -> list[str]:
    """Approve or reject one pending note, or all of them. Returns the notes decided on."""
    pending = pending_notes(repo)
    chosen = [n for n in pending if note is None or n == note]
    if approve:
        for n in chosen:
            remember(repo, n)
    if chosen:
        _save(repo / PENDING_FILE, [n for n in pending if n not in chosen],
              "Notes from GitHub issues, waiting for your approval")
    return chosen


def _save(path: Path, notes: list[str], title: str) -> None:
    notes = notes[-MAX_NOTES:]
    path.parent.mkdir(parents=True, exist_ok=True)
    ignore = path.parent / ".gitignore"
    if not ignore.exists():
        ignore.write_text("*\n", encoding="utf-8")
    header = f"# {title}\n<!-- updated {time.strftime('%Y-%m-%d %H:%M')} -->\n\n"
    path.write_text(header + "\n".join(f"- {n}" for n in notes) + "\n", encoding="utf-8")


def forget_all(repo: Path) -> int:
    notes = learned_notes(repo)
    path = learned_path(repo)
    path.unlink(missing_ok=True)
    (repo / PENDING_FILE).unlink(missing_ok=True)
    return len(notes)


def prompt_section(repo: Path) -> str:
    """The memory as text for the agent's first message ('' when there is none)."""
    parts = []
    team = repo / TEAM_FILE
    if team.is_file():
        parts.append(f"Team notes from {TEAM_FILE}:\n" + team.read_text(encoding="utf-8").strip())
    notes = learned_notes(repo)
    if notes:
        parts.append("What you learned in earlier runs on this project:\n" + "\n".join(f"- {n}" for n in notes))
    text = "\n\n".join(parts)
    return text[:MAX_PROMPT_CHARS]

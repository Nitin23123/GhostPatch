"""✅ Verify: check a change independently, whoever or whatever wrote it. No AI model involved.

`ghostpatch verify` compares your branch, uncommitted changes included, with where it left the main
branch, and answers four questions by running the project's own tests:

1. Regressions: does a test that passed before fail now?
2. Existing tests: were tests deleted or edited that the change would otherwise fail?
3. Proof: do the new tests fail without the change and pass with it?
4. Blast radius: what else could the change affect, and does a test reach it?

What can't be checked is reported as "couldn't verify", never as a pass.

To run the tests on the old code, the changes are taken out of the working folder for a moment. (Not
in a copy: editable installs, virtualenvs and node_modules would quietly test the wrong code there.)
They are saved in `.ghostpatch/verify-backup.json` first, so even a killed run loses nothing.
"""

from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

from ghostpatch import review
from ghostpatch.cifix import no_tests_ran, runner_missing
from ghostpatch.gitutil import git, is_git_repo
from ghostpatch.parsers import is_test_path, language_of
from ghostpatch.policy import protected_path, redact
from ghostpatch.proof import Proof, _put, changed_code, prove_fix
from ghostpatch.regression import WHOLE_SUITE, RegressionCheck, SuiteRun, check_fix, run_suite, suite_command

BACKUP_FILE = Path(".ghostpatch") / "verify-backup.json"
MAX_LISTED = 10
VERDICTS = {
    "verified": ("✅", "Verified"),
    "review": ("🟡", "Nothing broke, but a person should look"),
    "unverified": ("❔", "Couldn't verify"),
    "failed": ("❌", "Problems found"),
}
EXIT_CODES = {"verified": 0, "review": 0, "failed": 1, "unverified": 2}
ICONS = {"pass": "✅", "warn": "🟡", "unknown": "❔", "fail": "❌", "info": "ℹ"}
# Without the change the new tests couldn't even start: normal for a new function, but weaker evidence.
LOAD_ERRORS = re.compile(r"ImportError|ModuleNotFoundError|ERR_MODULE_NOT_FOUND|does not provide an export|"
                         r"\[build failed\]|could not compile|COMPILATION ERROR|Compilation failed")


class VerifyError(Exception):
    """A setup problem the user can fix."""


@dataclass
class Check:
    name: str
    status: str  # pass | warn | unknown | fail | info
    summary: str
    details: list[str] = field(default_factory=list)


@dataclass
class Change:
    base: str  # the commit compared with
    base_name: str
    originals: dict[str, str | None]  # path -> content before the change (None: the change added it)
    left_in: list[str]  # changed files that can't be taken out (binary, links, protected)

    @property
    def files(self) -> list[str]:
        return sorted([*self.originals, *self.left_in])


@dataclass
class Report:
    verdict: str
    base: str
    files: list[str]
    checks: list[Check]
    notes: list[str]
    seconds: float

    @property
    def exit_code(self) -> int:
        return EXIT_CODES[self.verdict]

    def markdown(self) -> str:
        icon, title = VERDICTS[self.verdict]
        lines = [f"## {icon} {title}", "", f"{len(self.files)} changed file(s), compared with {self.base}.", ""]
        for check in self.checks:
            lines.append(f"- {ICONS[check.status]} **{check.name}:** {check.summary}")
            lines += [f"    - {d}" for d in check.details[:MAX_LISTED]]
            if len(check.details) > MAX_LISTED:
                lines.append(f"    - and {len(check.details) - MAX_LISTED} more")
        if self.notes:
            lines += ["", *[f"> {n}" for n in self.notes]]
        return redact("\n".join(lines))

    def as_dict(self) -> dict[str, Any]:
        return {**asdict(self), "exit_code": self.exit_code}


# ------------------------------------------------------------------------------ the change


def _git_bytes(repo: Path, *args: str) -> bytes:
    proc = subprocess.run(["git", *args], cwd=repo, capture_output=True)
    if proc.returncode != 0:
        raise VerifyError(f"git {args[0]} failed: {proc.stderr.decode('utf-8', errors='replace').strip()}")
    return proc.stdout


def find_base(repo: Path, base: str | None = None) -> tuple[str, str]:
    """(commit, readable name) to compare with: where this branch left `base`, or the main branch."""
    if git(repo, "rev-parse", "--verify", "--quiet", "HEAD", check=False) == "":
        raise VerifyError("This repository has no commits yet, so there is nothing to compare with.")
    candidates = [base] if base else [
        git(repo, "rev-parse", "--abbrev-ref", "origin/HEAD", check=False), "origin/main", "origin/master", "main", "master"]
    for name in candidates:
        if not name or name.startswith("-") or name == "origin/HEAD":
            continue
        if git(repo, "rev-parse", "--verify", "--quiet", f"{name}^{{commit}}", check=False):
            commit = git(repo, "merge-base", name, "HEAD", check=False)
            if not commit:
                raise VerifyError(f"This branch shares no history with '{name}'. In CI, check out the full history "
                                  "(actions/checkout with fetch-depth: 0).")
            return commit, f"{name} ({commit[:7]})"
    if base:
        raise VerifyError(f"There is no branch or commit '{base}' here.")
    raise VerifyError("Couldn't tell which branch to compare with. Name it, e.g. `ghostpatch verify --base main`.")


def _text(data: bytes) -> str | None:
    try:
        return None if b"\0" in data else data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def find_change(repo: Path, base: str | None = None) -> Change:
    """Everything that differs from the base: commits on this branch, uncommitted edits and new files."""
    if not is_git_repo(repo):
        raise VerifyError("Verifying a change needs a git repository.")
    commit, name = find_base(repo, base)
    prefix = git(repo, "rev-parse", "--show-prefix")
    raw = _git_bytes(repo, "diff", "--name-status", "--no-renames", "--relative", "-z", commit, "--", ".")
    parts = [p.decode("utf-8", errors="surrogateescape") for p in raw.split(b"\0") if p]
    status = dict(zip(parts[1::2], parts[0::2]))
    untracked = _git_bytes(repo, "ls-files", "--others", "--exclude-standard", "-z", "--", ".")
    for path in untracked.split(b"\0"):
        if path:
            status.setdefault(path.decode("utf-8", errors="surrogateescape"), "A")

    originals: dict[str, str | None] = {}
    left_in = []
    for rel, kind in status.items():
        file = repo / rel
        before = after = None
        takeable = not protected_path(rel) and not file.is_symlink() and not file.is_dir() and kind in ("A", "M", "D")
        if takeable and kind != "A":
            entry = git(repo, "ls-tree", commit, "--", rel)
            takeable = entry.startswith("100")  # a regular file, not a link or a submodule
            if takeable:  # --filters: with the line endings a checkout would give it
                before = _text(_git_bytes(repo, "cat-file", "--filters", f"{commit}:{prefix}{rel}"))
                takeable = before is not None
        if takeable and file.is_file():
            after = _text(file.read_bytes())
            takeable = after is not None
        if not takeable:
            left_in.append(rel)
        elif before != after:
            originals[rel] = before
    return Change(commit, name, originals, left_in)


# ------------------------------------------------------------------------------ keeping your work safe


def _save_backup(repo: Path, paths: list[str]) -> None:
    from ghostpatch.history import _runs_dir

    files = {}
    for rel in paths:
        file = repo / rel
        files[rel] = ({"content": base64.b64encode(file.read_bytes()).decode("ascii"), "mode": file.stat().st_mode & 0o777}
                      if file.is_file() else None)
    _runs_dir(repo)  # creates .ghostpatch/ and keeps it out of git
    target = repo / BACKUP_FILE
    temporary = target.with_suffix(".tmp")
    temporary.write_text(json.dumps(files), encoding="utf-8")
    os.replace(temporary, target)  # never a half-written backup


def restore(repo: Path) -> list[str]:
    """Put every file back as it was before the run, and drop the backup. Returns the files that differed."""
    backup = repo / BACKUP_FILE
    if not backup.is_file():
        return []
    root, restored = repo.resolve(), []
    for rel, saved in json.loads(backup.read_text(encoding="utf-8")).items():
        file = repo / rel
        if protected_path(rel) or root not in file.resolve().parents:
            continue  # not something GhostPatch wrote
        content = base64.b64decode(saved["content"]) if saved else None
        if (file.read_bytes() if file.is_file() else None) != content:
            restored.append(rel)
            if content is None:
                file.unlink()
            else:
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_bytes(content)
        if saved:
            file.chmod(saved["mode"])  # a file that was taken out and put back lost its executable bit
    backup.unlink()
    return restored


# ------------------------------------------------------------------------------ the checks


def _baseline(repo: Path, change: Change, command: str) -> SuiteRun:
    current = {rel: _text((repo / rel).read_bytes()) if (repo / rel).is_file() else None for rel in change.originals}
    try:
        _put(repo, change.originals)
        return run_suite(repo, command)
    finally:
        _put(repo, current)


def _regressions(repo: Path, change: Change, command: str | None, say: Callable[[str], None]) -> list[Check]:
    name, tests_name = "Regressions", "Existing tests"
    if command is None:
        return [Check(name, "unknown", "GhostPatch couldn't tell how to run this project's tests. Use --test-command.")]
    say("Running the test suite without the change…")
    before = _baseline(repo, change, command)
    if not before.ran and no_tests_ran(before.output) and not runner_missing(before.output):
        return [Check(name, "warn", "There were no tests before this change, so there is nothing to compare with.")]
    if not before.ran or WHOLE_SUITE in before.failing:
        return [Check(name, "unknown", "The test suite doesn't run properly on the old code, so there is nothing to "
                      "compare with.", [before.headline] if before.headline else [])]
    if not before.passed and not re.search(r"\b[1-9]\d* (?:passed|packages? ok)", before.headline):
        return [Check(name, "unknown", "No test passes on the old code, so there is nothing that could break.",
                      [before.headline] if before.headline else [])]
    say("Running it with the change…")
    check = check_fix(repo, before, change.originals, set(change.originals))
    if not check.ran:
        return [Check(name, "unknown", "The test suite found no tests, didn't finish or couldn't start with the change.",
                      [check.after] if check.after else []),
                *_existing_tests(repo, change, check, tests_name)]  # e.g. every test was deleted
    broken = sorted(set(check.broken) - set(check.removed))
    checks = []
    if broken:
        say("Running it once more, to rule out tests that fail at random…")
        again = run_suite(repo, command)
        broken, unstable = sorted(set(broken) & again.failing), sorted(set(broken) - again.failing)
        if not broken:
            checks.append(Check(name, "unknown", "Some tests failed once and then passed, so the result isn't reliable.",
                                unstable))
    if broken:
        checks.append(Check(name, "fail", f"{len(broken)} test(s) fail with the change that didn't fail before.", broken))
    elif not checks:
        old = f" {check.already_failing} already failed before." if check.already_failing else ""
        checks.append(Check(name, "pass", f"Nothing broke ({check.before} → {check.after}).{old}"))
    checks += _existing_tests(repo, change, check, tests_name)
    return checks


def _existing_tests(repo: Path, change: Change, check: RegressionCheck, name: str) -> list[Check]:
    checks = []
    if check.removed:
        checks.append(Check(name, "fail", f"{len(check.removed)} deleted test(s) would fail with this change.", check.removed))
    if check.rewritten:
        checks.append(Check(name, "warn", f"{len(check.rewritten)} test(s) were edited, and their original versions fail "
                            "with this change. Check that the edits are right.", check.rewritten))
    gone = [p for p, before in change.originals.items()
            if before is not None and is_test_path(p) and not (repo / p).exists()]
    if gone and not check.removed:
        checks.append(Check(name, "warn", f"{len(gone)} test file(s) were deleted. Their tests don't fail with this change.",
                            sorted(gone)))
    return checks


def _proof(repo: Path, change: Change, suite_clean: bool, say: Callable[[str], None]) -> Check:
    name = "Proof"
    code = [p for p in changed_code(repo, change.originals, set(change.originals)) if language_of(p) is not None]
    if not code:
        return Check(name, "info", "No code changed, so there is nothing to prove.")
    say("Running the new tests without the change, then with it…")
    proof = prove_fix(repo, change.originals, set(change.originals))
    details = [d for d in (f"without the change: {proof.red}" if proof.red else "",
                           f"with the change: {proof.green}" if proof.green else "") if d]
    return _proof_check(name, proof, suite_clean, details)


def _proof_check(name: str, proof: Proof, suite_clean: bool, details: list[str]) -> Check:
    if proof.status == "proven" and LOAD_ERRORS.search(proof.red_output):
        return Check(name, "pass", "The new tests pass, and can't run at all without the change. That is normal for new "
                     "code; it doesn't show they would catch a bug in it.", details)
    if proof.status == "proven":
        return Check(name, "pass", "The new tests fail without the change and pass with it.", details)
    if proof.status == "not_red":
        return Check(name, "warn", "The changed tests also pass without the change, so they don't show what it does.", details)
    if proof.status == "not_green" and suite_clean:
        return Check(name, "unknown", "The changed test files contain tests that already failed before.", details)
    if proof.status == "not_green":
        return Check(name, "fail", "The changed tests fail.", details)
    if proof.status in ("no_test", "empty"):
        return Check(name, "warn", "No test was added or changed, so no test shows what the change does.")
    return Check(name, "unknown", "The changed tests couldn't be run.", details)


def _blast_radius(repo: Path, change: Change) -> Check:
    report = review.review_working_tree(repo, change.base)
    changed, affected, untested = report["changed"], report["affected"], report["untested"]
    if not changed:
        return Check("Blast radius", "info", "No changed functions were found.")
    summary = f"{len(changed)} function(s) changed, {len(affected)} more could be affected"
    if not untested:
        return Check("Blast radius", "pass", f"{summary}. Tests reach all of them.")
    return Check("Blast radius", "info", f"{summary}. No test reaches {len(untested)}:", [f"`{q}`" for q in untested])


def _verdict(checks: list[Check]) -> str:
    found = {c.status for c in checks}
    return "failed" if "fail" in found else "unverified" if "unknown" in found else "review" if "warn" in found else "verified"


def verify(repo: Path, base: str | None = None, test_command: str | None = None,
           say: Callable[[str], None] = lambda text: None) -> Report:
    """Check the current branch against `base`. The working folder is always put back as it was."""
    started = time.time()
    if (repo / BACKUP_FILE).is_file():
        raise VerifyError("Another verify is running here, or one was interrupted while your changes were taken out. "
                          "If none is running, get them back with `ghostpatch verify --restore`.")
    change = find_change(repo, base)
    if not change.files:
        raise VerifyError(f"There are no changes compared with {change.base_name}.")
    command = suite_command(repo, test_command)
    missing_folders = {folder for rel in change.originals for folder in (repo / rel).parents
                       if repo in folder.parents and not folder.exists()}
    _save_backup(repo, list(change.originals))
    try:
        checks = _regressions(repo, change, command, say)
        clean = checks[0].status == "pass"
        checks.append(_proof(repo, change, clean, say))
    finally:
        restore(repo)
        for folder in sorted(missing_folders, key=lambda f: len(f.parts), reverse=True):
            try:
                folder.rmdir()  # only a deleted file's old folder, and only when empty
            except OSError:
                pass
    checks.append(_blast_radius(repo, change))
    notes = []
    if change.left_in:
        notes.append("These changed files (binary, links or protected) stayed in place while testing the old code: "
                     + ", ".join(sorted(change.left_in)[:MAX_LISTED])
                     + (f" and {len(change.left_in) - MAX_LISTED} more" if len(change.left_in) > MAX_LISTED else ""))
    return Report(_verdict(checks), change.base_name, change.files, checks, notes, round(time.time() - started, 1))

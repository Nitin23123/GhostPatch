"""🛡 Regression guard: a fix must not break what already worked.

The red→green proof shows the fix does what it should. This shows it doesn't break anything
else. GhostPatch runs the project's whole test suite before the ghost starts (the baseline) and
again after the fix. A test that passed before and fails now is a regression: the ghost gets it
back ("your fix broke test_invoice_total") and has another go, automatically.

Tests that were already failing before the ghost started don't count against the fix.

A fix can also "pass" by changing the tests. So when it changed or deleted existing tests, their
original versions run against the fix too. A deleted test the fix would fail is a regression. An
edited one is reported for a person to check, because a test can be wrong about the intended behaviour.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

from ghostpatch.cifix import detect_test_command, headline, no_tests_ran, run_tests, runner_missing
from ghostpatch.parsers import is_test_path

SUITE_TIMEOUT_SECONDS = 900
MAX_OUTPUT_CHARS = 3000
WHOLE_SUITE = "(the test suite)"  # stands for a failure no single test name was found for

REFIX_TEMPLATE = """{issue}

Your fix made tests fail that passed before you started:
{broken}

The end of the test output:
{output}

Fix the code so the original bug stays fixed AND these tests pass again. Don't weaken or delete
tests to make them pass unless a test is clearly wrong about the intended behaviour."""


@dataclass
class SuiteRun:
    command: str
    passed: bool
    ran: bool  # False when the tests never ran: no runner, no tests, or a timeout
    failing: set[str] = field(default_factory=set)
    headline: str = ""
    output: str = ""


@dataclass
class RegressionCheck:
    status: str  # clean | regressed
    before: str
    after: str
    broken: list[str] = field(default_factory=list)  # passed before, fail now
    repaired: list[str] = field(default_factory=list)  # failed before, pass now
    already_failing: int = 0
    passed_after: bool = False  # the whole suite passes after the fix
    output: str = ""
    removed: list[str] = field(default_factory=list)  # the part of `broken` the fix deleted
    rewritten: list[str] = field(default_factory=list)  # edited tests whose original version fails now
    ran: bool = True  # False when the suite never ran after the fix, or didn't finish

    @property
    def summary(self) -> str:
        if self.status == "regressed":
            names = ", ".join(self.broken[:5]) + (f" and {len(self.broken) - 5} more" if len(self.broken) > 5 else "")
            gone = f" {len(self.removed)} of them were removed instead of fixed." if self.removed else ""
            return f"The fix breaks {len(self.broken)} test(s) that passed before: {names}.{gone}"
        note = f" ({self.already_failing} were already failing before the fix.)" if self.already_failing else ""
        if self.rewritten:
            return (f"The test suite passes only because {len(self.rewritten)} existing test(s) were edited: their "
                    f"original versions fail with this fix. Check those edits: {', '.join(self.rewritten[:5])}.{note}")
        return f"No regressions: the whole test suite ran before and after the fix, and nothing broke.{note}"

    def as_dict(self) -> dict:
        return {**asdict(self), "summary": self.summary}


def suite_command(repo: Path, command: str | None = None) -> str | None:
    """How to run the whole suite, asking pytest to list every failure by name."""
    chosen = command
    command = command or detect_test_command(repo)
    if command and "-m pytest" in command or (chosen and re.match(r"pytest\b[^|;&]*$", chosen)):
        # By default one test file that can't be imported stops pytest before it runs any test at all, and
        # two runs that tested nothing would look like "nothing broke".
        command += " -rfE -p no:cacheprovider --continue-on-collection-errors"
    return command


def failing_tests(output: str) -> set[str]:
    """Names of the failing tests in the output of pytest, node --test, go test, cargo test,
    Maven (Surefire) or Gradle."""
    lines = re.MULTILINE
    names = set(re.findall(r"^(?:FAILED|ERROR) (\S+)", output, flags=lines))  # pytest -rfE
    for match in re.finditer(r"^\s*✖ (.+?)(?: \([\d.]+m?s\))?\s*$", output, flags=lines):  # node
        if match.group(1).rstrip(":") != "failing tests":
            names.add(match.group(1))
    names |= set(re.findall(r"^\s*--- FAIL: (\S+)", output, flags=lines))  # go test
    names |= set(re.findall(r"^test (\S+) \.\.\. FAILED\s*$", output, flags=lines))  # cargo test
    # Maven lists each failure twice: "[ERROR] com.shop.CartTest.total -- Time elapsed ... <<< FAILURE!"
    # and, in its summary, "[ERROR]   CartTest.total:8 expected ...". Both become "CartTest.total".
    for cls, method in re.findall(r"^\[ERROR\] ([\w$.]+)\.(\w+)\s+-+\s+Time elapsed.*<<< (?:FAILURE|ERROR)!",
                                  output, flags=lines):
        names.add(f"{cls.rsplit('.', 1)[-1]}.{method}")
    for method, cls in re.findall(r"^\[ERROR\] (\w+)\(([\w$.]+)\)\s+Time elapsed.*<<< (?:FAILURE|ERROR)!",
                                  output, flags=lines):  # older Surefire: "total(com.shop.CartTest)"
        names.add(f"{cls.rsplit('.', 1)[-1]}.{method}")
    for cls, method in re.findall(r"^\[ERROR\]\s{2,}([\w$]+)\.(\w+)(?::\d+|\s)", output, flags=lines):
        names.add(f"{cls}.{method}")
    for cls, method in re.findall(r"^([\w$.]+) > (\w+)\(?.*?\)? FAILED\s*$", output, flags=lines):  # Gradle
        names.add(f"{cls.rsplit('.', 1)[-1]}.{method}")
    return names


def run_suite(repo: Path, command: str) -> SuiteRun:
    run = run_tests(repo, command, timeout=SUITE_TIMEOUT_SECONDS, env={"PYTHONDONTWRITEBYTECODE": "1"})
    ran = not (runner_missing(run.output) or no_tests_ran(run.output) or "did not finish within" in run.output)
    failing = failing_tests(run.output) if not run.passed else set()
    if not run.passed and not failing:
        failing = {WHOLE_SUITE}  # e.g. an import error that stops the whole suite
    return SuiteRun(command, run.passed, ran, failing, headline(run.output), run.output[-MAX_OUTPUT_CHARS:])


def compare(before: SuiteRun, after: SuiteRun) -> RegressionCheck:
    broken = sorted(after.failing - before.failing)
    repaired = sorted(before.failing - after.failing)
    return RegressionCheck("regressed" if broken else "clean", before.headline, after.headline, broken, repaired,
                           len(before.failing - {WHOLE_SUITE}), after.passed, after.output, ran=after.ran)


def _mentions(name: str, text: str) -> bool:
    """Whether a failing test's name, as its runner prints it, is defined somewhere in `text`."""
    leaf = name.split("::")[-1].split("[")[0]  # pytest, cargo
    if re.fullmatch(r"Test\w*/.*", leaf):
        leaf = leaf.split("/")[0]  # a Go subtest
    elif re.fullmatch(r"[\w$]+\.\w+", leaf):
        leaf = leaf.rsplit(".", 1)[-1]  # Java: Class.method
    return re.search(rf"(?<!\w){re.escape(leaf)}(?!\w)", text) is not None


def check_fix(repo: Path, baseline: SuiteRun, originals: dict[str, str | None], changed_files: set[str]) -> RegressionCheck:
    """Run the suite after a fix, and once more with the original version of any test the fix changed."""
    from ghostpatch.parsers_typed import rust_split
    from ghostpatch.proof import _put, _read, rust_tests_changed

    check = compare(baseline, run_suite(repo, baseline.command))
    current = {rel: _read(repo / rel) for rel in changed_files}
    restored: dict[str, str | None] = {}
    for rel, now in current.items():
        before = originals.get(rel)
        if before is None or before == now:
            continue
        if is_test_path(rel):
            restored[rel] = before
        elif rust_tests_changed(rel, before, now) and rust_split(before)[1]:  # the fixed code, the original tests
            restored[rel] = rust_split(now or "")[0].rstrip() + "\n\n" + rust_split(before)[1] + "\n"
    if not restored:
        return check
    try:
        _put(repo, restored)
        original = run_suite(repo, baseline.command)
    finally:
        _put(repo, {rel: current[rel] for rel in restored})
    hidden = original.failing - baseline.failing - set(check.broken)
    old_text = "\n".join(originals[rel] or "" for rel in restored)
    new_text = "\n".join(text for rel, text in current.items() if text and (rel in restored or is_test_path(rel)))
    check.removed = sorted(n for n in hidden if (n.endswith(".py") and not (repo / n).is_file())
                           or (_mentions(n, old_text) and not _mentions(n, new_text)))
    check.rewritten = sorted(hidden - set(check.removed))
    if check.removed:
        check.broken = sorted({*check.broken, *check.removed})
        check.status, check.output = "regressed", original.output
    return check


def refix_brief(issue: str, check: RegressionCheck) -> str:
    broken = "\n".join(f"- {name}" + (" (you removed this test: restore it)" if name in check.removed else "")
                       for name in check.broken)
    return REFIX_TEMPLATE.format(issue=issue, broken=broken,
                                 output=check.output[-2000:])

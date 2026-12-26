"""GhostPatch's own checks can't be fooled: deleted tests, edits by shell command, piped test runs, timeouts."""

import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from ghostpatch import cifix, history, regression
from ghostpatch.agent import Agent
from ghostpatch.confidence import assess
from ghostpatch.graph import CodeGraph
from ghostpatch.policy import reports_test_result
from ghostpatch.proof import prove_fix, tests_only as only_tests_guard
from ghostpatch.regression import SuiteRun, check_fix, refix_brief, run_suite, suite_command
from ghostpatch.session import run_session
from ghostpatch.tools import Workspace
from test_agent import FakeClient, SilentUI, reply, tool_call
from test_core import config, edit, finish, make

PYTHON = f'"{sys.executable}"'
CALC = {
    "calc.py": "def add(a, b):\n    return a + b\n",
    "conftest.py": "",
    "test_calc.py": ("from calc import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n\n\n"
                     "def test_neg():\n    assert add(-1, -2) == -3\n"),
}
BROKEN = "def add(a, b):\n    return abs(a) + abs(b)\n"
WITHOUT_NEG = CALC["test_calc.py"].split("\n\n\ndef test_neg")[0] + "\n"


@pytest.fixture(autouse=True)
def this_python(monkeypatch):
    monkeypatch.setattr(cifix, "project_python", lambda repo: PYTHON)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    return make(tmp_path / "repo", CALC)


@pytest.fixture
def ws(repo: Path) -> Workspace:
    return Workspace(repo, approve_command=lambda c: True)


def script(repo: Path, code: str) -> str:
    """A command that runs `code`, kept outside the repository."""
    path = repo.parent / "script.py"
    path.write_text(code, encoding="utf-8")
    return f'{PYTHON} "{path}"'


def guard(repo: Path, changes: dict[str, str | None]):
    baseline = run_suite(repo, suite_command(repo))
    assert baseline.passed
    for rel, text in changes.items():
        (repo / rel).unlink() if text is None else (repo / rel).write_bytes(text.encode())
    check = check_fix(repo, baseline, {rel: CALC.get(rel) for rel in changes}, set(changes))
    for rel, text in changes.items():  # the fix's own version is back in place
        assert (repo / rel).read_bytes().decode() == text if text is not None else not (repo / rel).exists()
    return check


# ------------------------------------------------------------------ the regression guard


@pytest.mark.parametrize("tests", [
    {"test_calc.py": WITHOUT_NEG},
    {"test_calc.py": None, "test_other.py": "def test_ok():\n    assert True\n"},
])
def test_deleting_a_test_the_fix_breaks_is_a_regression(repo: Path, tests: dict):
    check = guard(repo, {"calc.py": BROKEN, **tests})
    assert check.status == "regressed" and check.broken == check.removed == ["test_calc.py::test_neg"]
    assert "removed" in check.summary and "restore it" in refix_brief("bug", check)


@pytest.mark.parametrize("weaker", [
    CALC["test_calc.py"].replace("== -3", "== 3"),
    CALC["test_calc.py"].replace("def test_neg", "import pytest\n@pytest.mark.skip\ndef test_neg"),
])
def test_editing_a_test_the_fix_breaks_is_reported(repo: Path, ws: Workspace, weaker: str):
    check = guard(repo, {"calc.py": BROKEN, "test_calc.py": weaker})
    assert check.status == "clean" and check.rewritten == ["test_calc.py::test_neg"]
    assert "original versions fail" in check.summary and "nothing broke" not in check.summary
    ws.changed_files = {"calc.py"}
    confidence = assess(ws, None, check)
    assert confidence["level"] != "high" and "were edited" in confidence["summary"]


def test_harmless_test_changes_are_clean(repo: Path):
    check = guard(repo, {"calc.py": CALC["calc.py"] + "# faster\n", "test_calc.py": WITHOUT_NEG})
    assert check.status == "clean" and not check.removed and not check.rewritten


def test_rust_tests_inside_a_source_file_are_checked_too(tmp_path: Path, monkeypatch):
    tests = "#[cfg(test)]\nmod tests {\n    #[test]\n    fn neg() { assert_eq!(super::add(-1), 0); }\n}\n"
    now = "pub fn add(a: i32) -> i32 { a + 2 }\n"
    seen = []

    def fake_suite(repo, command):  # no Rust toolchain needed: `neg` fails whenever it is there
        text = (repo / "lib.rs").read_text(encoding="utf-8")
        seen.append(text)
        failing = {"tests::neg"} if "fn neg" in text else set()
        return SuiteRun(command, not failing, True, failing)

    monkeypatch.setattr(regression, "run_suite", fake_suite)
    make(tmp_path, {"lib.rs": now})
    before = {"lib.rs": "pub fn add(a: i32) -> i32 { a + 1 }\n\n" + tests}
    check = check_fix(tmp_path, SuiteRun("cargo test", True, True), before, {"lib.rs"})
    assert check.removed == ["tests::neg"] and check.status == "regressed"
    assert "a + 2" in seen[1] and "fn neg" in seen[1]  # the fixed code with the original tests
    assert (tmp_path / "lib.rs").read_text(encoding="utf-8") == now


def test_a_session_that_deletes_the_failing_test_is_not_fixed(repo: Path):
    client = FakeClient([edit("1", "a + b", "abs(a) + abs(b)", path="calc.py"),
                         edit("2", CALC["test_calc.py"], WITHOUT_NEG, path="test_calc.py"), finish("3")])
    outcome = run_session(repo, config(), client, SilentUI(), "add is wrong", approve_command=lambda c: True,
                          prove=False)
    assert not outcome.fixed and outcome.regression.removed == ["test_calc.py::test_neg"]
    assert "you removed this test" in client.requests[3]["messages"][1]["content"]


# ------------------------------------------------------------------ edits by shell command


def test_edits_by_command_are_recorded_and_undone(repo: Path, ws: Workspace):
    out = ws.run_command(script(repo, "import os\nopen('calc.py', 'a').write('# x\\n')\n"
                                      "open('new.py', 'w').write('y = 1\\n')\nos.remove('test_calc.py')\n"))
    assert "Files this command changed: calc.py, new.py, test_calc.py" in out
    assert ws.changed_files == {"calc.py", "new.py", "test_calc.py"} and ws.last_edit_at > 0
    assert ws.originals == {"calc.py": CALC["calc.py"], "new.py": None, "test_calc.py": CALC["test_calc.py"]}
    history.save_run(repo, issue="x", provider="p", model="m", fixed=True, summary="s", steps=1, prompt_tokens=0,
                     completion_tokens=0, changed_files=ws.changed_files, originals=ws.originals)
    history.undo_run(repo)
    assert (repo / "calc.py").read_bytes().decode() == CALC["calc.py"] and (repo / "test_calc.py").is_file()
    assert not (repo / "new.py").exists()


def test_a_guarded_step_cannot_change_code_by_command(repo: Path, ws: Workspace):
    ws.write_guard = only_tests_guard
    out = ws.run_command(script(repo, "open('calc.py', 'a').write('# x\\n')\nopen('evil.py', 'w').write('x = 1')\n"
                                      "open('test_new.py', 'w').write('def test_x(): pass\\n')\n"))
    assert "were not allowed and have been undone" in out and ws.changed_files == {"test_new.py"}
    assert (repo / "calc.py").read_bytes().decode() == CALC["calc.py"] and not (repo / "evil.py").exists()


def test_temporary_binary_and_report_files_are_not_edits(repo: Path, ws: Workspace):
    ws.create_file("tmp.py", "x = 1\n")
    ws.run_command(script(repo, "import os\nos.remove('tmp.py')\nopen('data.bin', 'wb').write(b'\\0\\xff')\n"))
    assert ws.changed_files == set() and ws.originals == {}
    ws.run_command(f"{PYTHON} -m pytest -q --junitxml=report.xml")
    assert (repo / "report.xml").is_file() and ws.changed_files == set() and ws.last_test_run[1]


@pytest.mark.skipif(not shutil.which("git"), reason="needs git")
def test_files_git_ignores_are_not_edits(repo: Path, ws: Workspace):
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    (repo / ".gitignore").write_text("*.log\n", encoding="utf-8")
    ws.run_command(script(repo, "open('run.log', 'w').write('hi')\nopen('kept.txt', 'w').write('hi')\n"))
    assert ws.changed_files == {"kept.txt"}


def test_command_edits_reach_the_blast_radius(repo: Path):
    graph = CodeGraph(repo)
    try:
        ws = Workspace(repo, approve_command=lambda c: True, graph=graph)
        ws.run_command(script(repo, "s = open('calc.py').read()\nopen('calc.py', 'w').write(s.replace('a + b', 'b + a'))\n"))
        assert ws.edited_symbols == {"calc.add": "add"}
    finally:
        graph.close()


def test_a_deleted_test_file_proves_nothing(repo: Path):
    (repo / "test_calc.py").unlink()
    assert prove_fix(repo, CALC, {"calc.py", "test_calc.py"}).status == "no_test"


# ------------------------------------------------------------------ what counts as a passing run


@pytest.mark.parametrize("command, trusted", [
    ("pytest -q", True), ("pytest -q 2>&1", True), ("pytest && echo ok", True), ('pytest -k "a|b"', True),
    ("pytest | tail -5", False), ("pytest || true", False), ("pytest; echo done", False), ("pytest & echo done", False),
    ("pytest\necho done", False), ("echo pytest", False),
])
def test_which_exit_codes_are_the_tests_own(command: str, trusted: bool):
    assert reports_test_result(command) is trusted


def test_a_piped_failing_run_is_not_a_pass(repo: Path, ws: Workspace):
    (repo / "calc.py").write_text(BROKEN, encoding="utf-8")
    out = ws.run_command(f"{PYTHON} -m pytest -q | " + script(repo, "import sys\nprint(sys.stdin.read())"))
    assert "exit code: 0" in out and "1 failed" in out and "doesn't count as verification" in out
    assert ws.last_test_run is None


@pytest.mark.parametrize("value, fixed", [(True, True), ("true", True), ("True", True), (False, False),
                                          ("false", False), ("no", False), ("", False), (None, False)])
def test_finish_reads_booleans_sent_as_text(ws: Workspace, value, fixed: bool):
    client = FakeClient([reply(None, [tool_call("1", "finish", summary="s", fixed=value)])])
    assert Agent(client, "m", ws, SilentUI()).run("bug").fixed is fixed


# ------------------------------------------------------------------ timeouts


def test_a_timeout_stops_everything_the_command_started(repo: Path, ws: Workspace):
    child = "import time\ntime.sleep(6)\nopen('late.txt', 'w').write('still running')\n"
    (repo.parent / "child.py").write_text(child, encoding="utf-8")
    command = script(repo, f"import subprocess, sys\nsubprocess.run([sys.executable, {str(repo.parent / 'child.py')!r}])\n")
    started = time.time()
    assert "timed out after 2 seconds" in ws.run_command(command, timeout=2)
    assert time.time() - started < 5.5
    run = cifix.run_tests(repo, command, timeout=1)
    assert not run.passed and "did not finish within 1 seconds" in run.output
    time.sleep(6)
    assert not (repo / "late.txt").exists()

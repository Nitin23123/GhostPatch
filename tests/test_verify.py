"""`ghostpatch verify`: checks a real git branch, and always gives the working folder back untouched."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from ghostpatch import cifix, cli, regression, verify as v
from test_core import make

CALC = "def add(a, b):\n    return a - b\n\n\ndef double(a):\n    return a * 2\n"
FIXED = CALC.replace("a - b", "a + b")
TESTS = "from calc import double\n\n\ndef test_double():\n    assert double(2) == 4\n"
NEW_TEST = "from calc import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n"


@pytest.fixture(autouse=True)
def this_python(monkeypatch):
    monkeypatch.setattr(cifix, "project_python", lambda repo: f'"{sys.executable}"')


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True).stdout.strip()


def start(root: Path, files: dict) -> Path:
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    for key, value in (("user.name", "T"), ("user.email", "t@example.com"), ("core.autocrlf", "false")):
        git(root, "config", key, value)
    make(root, {".gitignore": "__pycache__/\n", "conftest.py": "", **files})
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "initial")
    git(root, "switch", "-q", "-c", "feature")
    return root


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    return start(tmp_path / "repo", {"calc.py": CALC, "test_calc.py": TESTS})


def files_of(repo: Path) -> dict:
    return {p.relative_to(repo).as_posix(): p.read_bytes() for p in repo.rglob("*")
            if p.is_file() and not {".git", ".ghostpatch", "__pycache__"} & set(p.parts)}


def check(repo: Path, **kwargs):
    before, status = files_of(repo), git(repo, "status", "--porcelain")
    report = v.verify(repo, **kwargs)
    assert files_of(repo) == before and git(repo, "status", "--porcelain") == status
    assert not (repo / v.BACKUP_FILE).exists()
    return report, {c.name: c for c in report.checks}


def test_a_proven_fix_is_verified_committed_or_not(repo: Path):
    make(repo, {"calc.py": FIXED})
    git(repo, "commit", "-qam", "fix")
    make(repo, {"test_add.py": NEW_TEST})  # not committed
    report, checks = check(repo)
    assert report.verdict == "verified" and report.exit_code == 0 and report.files == ["calc.py", "test_add.py"]
    assert "fail without the change" in checks["Proof"].summary and "1 failed" in checks["Proof"].details[0]
    assert checks["Regressions"].status == "pass" and "Tests reach all" in checks["Blast radius"].summary
    assert "Verified" in report.markdown()


def test_a_broken_test_is_a_problem(repo: Path):
    make(repo, {"calc.py": FIXED.replace("a * 2", "a * 3"), "test_add.py": NEW_TEST})
    report, checks = check(repo)
    assert report.verdict == "failed" and report.exit_code == 1
    assert checks["Regressions"].details == ["test_calc.py::test_double"] and checks["Proof"].status == "pass"


def test_deleting_or_weakening_the_test_is_noticed(repo: Path):
    broken = CALC.replace("a * 2", "a * 3")
    make(repo, {"calc.py": broken, "test_other.py": "def test_ok():\n    assert True\n"})
    (repo / "test_calc.py").unlink()
    report, checks = check(repo)
    assert report.verdict == "failed" and checks["Existing tests"].details == ["test_calc.py::test_double"]
    (repo / "test_other.py").unlink()  # now no test is left at all
    report, checks = check(repo)
    assert report.verdict == "failed" and checks["Existing tests"].details == ["test_calc.py::test_double"]
    make(repo, {"test_calc.py": TESTS.replace("== 4", "== 6")})
    report, checks = check(repo)
    assert report.verdict == "review" and checks["Existing tests"].status == "warn"


def test_changes_without_a_telling_test_need_a_person(repo: Path):
    make(repo, {"calc.py": FIXED})
    report, checks = check(repo)
    assert report.verdict == "review" and "No test was added" in checks["Proof"].summary
    assert "`calc.add`" in checks["Blast radius"].details
    make(repo, {"test_more.py": TESTS})  # passes either way
    assert "also pass without" in check(repo)[1]["Proof"].summary


def test_tests_for_new_code_are_called_weaker_evidence(repo: Path):
    make(repo, {"extra.py": "def one():\n    return 1\n",
                "test_extra.py": "from extra import one\n\n\ndef test_one():\n    assert one() == 1\n"})
    report, checks = check(repo)
    assert report.verdict == "verified" and "normal for new code" in checks["Proof"].summary


def test_what_cannot_be_checked_is_not_a_pass(repo: Path, tmp_path: Path):
    make(repo, {"calc.py": FIXED, "test_add.py": NEW_TEST})
    report, checks = check(repo, test_command="no-such-test-runner")
    assert report.verdict == "unverified" and report.exit_code == 2 and checks["Regressions"].status == "unknown"

    broken = start(tmp_path / "broken", {"calc.py": CALC, "test_calc.py": "import nothing_like_this\n"})
    make(broken, {"calc.py": FIXED})
    assert check(broken)[0].verdict == "unverified"

    make(repo, {"calc.py": FIXED.replace("a * 2", "a * 3"), "test_broken.py": "import nothing_like_this\n"})
    git(repo, "add", "test_broken.py")
    git(repo, "commit", "-qm", "a test file that can't be imported")
    report, checks = check(repo, base="HEAD")  # it doesn't hide what the other files show
    assert checks["Regressions"].details == ["test_calc.py::test_double"]

    untested = start(tmp_path / "untested", {"calc.py": CALC})
    make(untested, {"calc.py": FIXED, "test_add.py": NEW_TEST})
    report, checks = check(untested)
    assert report.verdict == "review" and "no tests before" in checks["Regressions"].summary


def test_a_test_that_fails_at_random_is_not_blamed_on_the_change(repo: Path, monkeypatch):
    make(repo, {"calc.py": FIXED, "test_add.py": NEW_TEST})
    results = [set(), {"test_calc.py::test_double"}, set()]  # before, after, once more

    def fake(repo, command):
        failing = results.pop(0)
        return regression.SuiteRun(command, not failing, True, failing, "1 passed")

    monkeypatch.setattr(v, "run_suite", fake)
    monkeypatch.setattr(regression, "run_suite", fake)
    report, checks = check(repo)
    assert report.verdict == "unverified" and checks["Regressions"].details == ["test_calc.py::test_double"]


def test_binary_and_windows_files_survive(repo: Path):
    git(repo, "config", "core.autocrlf", "true")
    (repo / "calc.py").write_bytes(FIXED.replace("\n", "\r\n").encode())
    (repo / "logo.bin").write_bytes(b"\0\xff\x00")
    (repo / "latin.txt").write_bytes("café".encode("latin-1"))
    make(repo, {"pkg/new.py": "x = 1\n", "test_add.py": NEW_TEST})
    report, checks = check(repo)
    assert report.verdict == "verified" and "latin.txt, logo.bin" in report.notes[0]


def test_an_interrupted_run_loses_nothing(repo: Path, monkeypatch, capsys):
    make(repo, {"calc.py": FIXED, "test_add.py": NEW_TEST})
    mine = files_of(repo)

    def ctrl_c(*args):
        assert (repo / "calc.py").read_text(encoding="utf-8") == CALC  # taken out at this moment
        raise KeyboardInterrupt

    monkeypatch.setattr(v, "run_suite", ctrl_c)
    assert cli.main(["verify", "--repo", str(repo)]) == 130 and files_of(repo) == mine

    # Killed outright: nothing could clean up.
    v._save_backup(repo, ["calc.py", "test_add.py"])
    make(repo, {"calc.py": CALC})
    (repo / "test_add.py").unlink()
    assert cli.main(["verify", "--repo", str(repo)]) == 2 and "--restore" in capsys.readouterr().err.replace("\n", " ")
    assert cli.main(["verify", "--restore", "--repo", str(repo)]) == 0 and files_of(repo) == mine
    assert not (repo / v.BACKUP_FILE).exists()


def test_the_base_branch_and_a_subfolder(tmp_path: Path):
    root = start(tmp_path / "mono", {"app/calc.py": CALC, "app/test_calc.py": TESTS, "app/conftest.py": "", "other.txt": "a\n"})
    git(root, "switch", "-q", "main")
    make(root, {"app/later.py": "y = 1\n"})
    git(root, "add", "-A")
    git(root, "commit", "-qm", "main moved on")
    git(root, "switch", "-q", "feature")
    make(root, {"app/calc.py": FIXED, "app/test_add.py": NEW_TEST, "other.txt": "b\n"})
    report = v.verify(root / "app")
    assert report.files == ["calc.py", "test_add.py"] and report.verdict == "verified"  # not main's later.py
    with pytest.raises(v.VerifyError, match="no branch or commit 'nope'"):
        v.verify(root / "app", base="nope")


def test_the_command_line(repo: Path, tmp_path: Path, monkeypatch, capsys):
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary.md"))
    where = ["--repo", str(repo)]
    assert cli.main(["verify", *where]) == 2 and "no changes" in capsys.readouterr().err
    make(repo, {"calc.py": FIXED})
    assert cli.main(["verify", "--strict", "--json", *where]) == 1
    data = json.loads(capsys.readouterr().out)
    assert data["verdict"] == "review" and data["exit_code"] == 0
    assert "a person should look" in (tmp_path / "summary.md").read_text(encoding="utf-8")
    assert cli.main(["verify", "--repo", str(tmp_path)]) == 2 and "git repository" in capsys.readouterr().err

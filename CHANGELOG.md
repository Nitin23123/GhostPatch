# Changelog

## 0.10.0: verify any change, and checks that are harder to fool

### New
- **✅ `ghostpatch verify`** checks a change independently, whoever or whatever wrote it, without an AI model
  or API key. It compares your branch (uncommitted changes included) with the main branch: does anything
  that passed before fail now, were existing tests deleted or edited to pass, do the new tests fail
  without the change, and what else could it affect? What can't be checked is "couldn't verify" (exit
  code 2), never a pass.

### Fixed
- The regression guard notices when a fix deletes or edits existing tests: their original versions run
  against the fix too. A deleted test the fix would fail goes back to the ghost like any regression; an
  edited one lowers the confidence, is named in the pull request and makes a night shift pull request a draft.
- Files changed by a shell command are recorded like any other edit, so undo, diffs, pull requests and the
  tournament include them, and a step that may only write tests can't change code through a command.
- A test file that can't be imported no longer keeps the regression guard from running all the others.
- `pytest | tail`, `pytest; echo done` and `pytest || true` no longer count as a passing test run.
- A model that answers `fixed: "false"` (as text) is no longer taken to have fixed the bug.
- A command that times out is stopped together with everything it started. On Windows GhostPatch used to
  wait until it ended by itself.
- The night shift skips an issue it can't read from GitHub and carries on, and it always saves its report,
  also when something unexpected stops it.
- When rate limited, GhostPatch waits as long as the provider asks instead of a fixed time. If that is over
  two minutes it switches to the next provider; with no other provider it waits up to five minutes.

### Security
- Notes the ghost saves while working on a GitHub issue, which anyone can write, wait for your approval
  (`ghostpatch memory --approve`, or the dashboard's Setup view) before any run reads them.

## 0.9.0: Go, Rust and Java; secure and fast on big projects

### Security
A security review of the whole tool, with every finding fixed and covered by tests:
- The ghost can no longer read or write anything in `.git/` or `.ghostpatch/` (which let it add a
  git hook or rewrite what `undo` does without any approval), or read `.env` files.
- Commands the ghost runs, and every test run, start without API keys and GitHub tokens in their
  environment. On Windows they can't run a `python.bat` planted in the project.
- `safe` approval no longer runs test or git commands with options that reach outside the project
  (git `--output` / `--no-index`, pytest `--basetemp` / `-c` / `-p`, `go test -exec`, cargo
  `--config`, Maven `-f` / `-D…`, Gradle init scripts, `..` or absolute paths), nor a Python given
  by a relative path.
- `undo` ignores run records whose paths point outside the project or into `.git/`.
- Listing and searching files don't follow symlinks or junctions out of the project.
- Secrets are redacted from run history, shared pages, pull requests, commit messages and issue
  comments.
- A project's `.env` can no longer set `GHOSTPATCH_BASE_URL` (where your key is sent),
  `GHOSTPATCH_APPROVE` or `GHOSTPATCH_FALLBACK`; GhostPatch ignores them and says so.
- Only comments by a repository's owners, members and collaborators reach the ghost. The Action
  removes the token `actions/checkout` leaves in the repository and pushes through the GitHub CLI;
  the workflow templates no longer persist checkout credentials.
- The dashboard can't be framed by other sites. The stack-trace parser can't be slowed down by
  crafted output.
- New: [SECURITY.md](SECURITY.md) with how to report a vulnerability, and issue templates.

### Big repositories
Tested on Tokio, Prometheus, NestJS, Django and Guava (800 to 3,300 files):
- A name shared by many functions gets no name-only link, a call links to one overload of a
  method, and a library copied into two folders resolves to the nearest copy: Tokio went from
  609,000 links (2% certain) to 30,000 (37%), Guava from 743,000 to 249,000.
- An edit relinks only the calls it can affect: re-indexing after an edit takes 0.1 to 1.2 s
  instead of up to 7 s. Checking for changes uses the directory listing's own file times
  (Django: 2.8 s to 0.4 s).
- The graph database uses WAL mode with a busy timeout, so the dashboard's threads don't block
  each other. Where-to-look skips files that share no word with the report.
- The first index shows a progress spinner.

### Fixed
- The benchmark now stops as soon as the provider's daily quota is used up.
- `ghostpatch init` catches a key that didn't paste (some Windows terminals save one character from a
  hidden prompt) and asks again visibly; `doctor` names a broken key instead of "Error code: 400".
- Workflow templates use the Action's `@v0` tag (the latest 0.x release) instead of `@main`.

### Go, Rust and Java, and more
- **🌍 Go, Rust and Java.** The code graph, the agent's tools, the red→green proof, the regression
  guard, the tournament, haunt mode, crash tracing and the benchmark now work on Go, Rust and Java
  projects too:
  - Calls are linked by each language's rules: Go packages are folders and imports go through
    `go.mod`; Rust follows `use crate::…` / `super::…`, module paths and every `impl` block of a type; in
    Java a bare `total()` is the class's own method, and classes are found through the file, its
    imports and its package. Where the code states a type (`cart *Cart`, `Cart cart`,
    `let cart = Cart::new()`, a Java field), a call on it links to that type's method exactly.
    Calls into the standard library get no link instead of a wrong one.
  - Tests are recognised as each language marks them: Go `TestXxx` in `_test.go`, Rust `#[test]` and
    `#[cfg(test)]` modules (also inside source files, and calls inside `assert_eq!` and other
    macros), JUnit `@Test`.
  - GhostPatch runs `go test`, `cargo test`, Maven and Gradle (or `mvnw` / `gradlew`), reads each
    one's failing tests and summary, and runs just the new tests for the proof. A Rust fix proven by
    a test in the same file works: the fix comes out, the new test stays in.
  - Go panics, Rust panics and Java exceptions are mapped onto the graph by `ghostpatch trace`.
  - `ghostpatch doctor` checks for the toolchains a project needs; `safe` approval runs Maven and
    Gradle tests without asking.
  - Six new benchmark cases (two per language). The where-to-look ranker, unchanged, puts the bug
    first in five of them and in the top 5 in all six.
- The tournament's cross-examination now swaps a rival's tests in at their own paths instead of
  renaming them, which Go (one namespace per package) and Java (class = file name) need.
- The proof reports a test runner that couldn't start (for example an executable blocked by
  Windows Application Control) as "couldn't run", never as a failing test.
- **`ghostpatch bench --full`** judges the whole fixing session (where to look first, the regression
  guard, the regression-test writer and the proof) instead of the bare agent, and records the proof
  and guard verdicts for each case. Its results are kept apart from the bare-agent columns.

## 0.8.0: a stronger core

- **🛡 Regression guard.** GhostPatch runs the whole test suite before the ghost starts and again
  after the fix. Tests that passed before and fail now go straight back to the ghost (up to twice);
  a fix that still breaks something is not called fixed. Tests that were already failing don't
  count against it. In a tournament, a candidate that breaks tests is disqualified. The result is
  in the terminal, the dashboard (a new Guard toggle and card) and the pull request, and it feeds
  the confidence score. `--no-regression` turns it off.
- **🎯 Where to look first.** Before the first step, GhostPatch ranks the code most likely at fault:
  names and words from the report (including parameter names), quoted messages found in the code,
  then along the call graph towards the cause, with matching tests pointing at the code they test.
  The top suspects' source goes into the ghost's first message, and into ask mode's too.
  `ghostpatch bench --localize` measures it without a model: the buggy function is in the top 5
  for 25 of 25 benchmark cases (top 3: 23, first: 13).
- **A precise call graph.** Calls are resolved through imports, relative imports, module aliases,
  decorators and `self`/`this` (JS/TS imports and `this.` too), instead of matching every function
  with the same name. Impact reports, the blast radius, test coverage, haunt rankings and ask's call
  flow all get more accurate; calls on unknown objects still fall back to the name and are labelled
  "(matched by name)".
- **🧪 Every fix gets a proof.** If the ghost wrote no test, a test-only step writes a regression
  test before the red-green proof runs.
- **Fewer wasted steps.** A new `read_symbol` tool shows just one function. `edit_file` now applies
  an edit whose spacing is off (tabs for spaces, wrong indentation) when exactly one place matches.
- **Benchmark: 25 cases** (was 10), all validated, including a bug another function quietly
  compensates for, CSV escaping, cache keys, off-by-ones, shared mutable defaults and five new
  TypeScript cases.

## 0.7.0: proof, not promises, and a ghost that works nights

- **🔴→🟢 Red-green proof.** After every fix, GhostPatch runs the new tests itself: with the fix
  taken out (they must fail), then with it in place (they must pass). The result is shown in the
  terminal, the dashboard and the pull request, and moves the confidence score. Tests that pass
  either way are reported as proving nothing. `--no-proof` skips it.
- **🏆 Fix tournament** (`--candidates N`). Independent fixes compete, each with its own strategy
  (direct, test first, graph first), one after another from the same starting point. They are
  judged on their proofs, confidence scores and cross-examination (every fix must pass its rivals'
  proven tests), with a small penalty for big diffs. The winner is applied; the rest are discarded.
- **👻 Haunt mode** (`ghostpatch haunt`). Ranks functions by risk from the code graph and git history,
  sends a test-only haunter at the riskiest, runs its tests, and asks a skeptic to confirm every
  failure. Confirmed bugs keep their failing test as proof; `--fix` (or one click in the dashboard)
  fixes them, proven by that same test. `--list` shows the ranking without using the model.
- **🌙 Night shift** (`ghostpatch nightshift`). Fixes every open issue with a label, opens a pull
  request for each verified fix (a draft if it isn't proven), rolls back failed attempts, optionally
  haunts and fixes new bugs, and writes a morning report (terminal, `.ghostpatch/reports/`, the
  Actions summary and the dashboard's new Night shift tab). It refuses to run in `ask` mode, and in
  `safe` mode it declines any command that would need approval.
- **💬 Ask the graph** (`ghostpatch ask`). A read-only agent answers questions about the code, citing
  `path:line`, and GhostPatch draws the call flow between the functions it mentions from the code graph.
- **The GitHub Action gains tasks**: `ci-fix`, `fix-issue` (label an issue, get a pull request),
  `nightshift` and `haunt`, with example workflows in `docs/`. Inputs reach the script as environment
  variables, so text from an issue can't inject shell commands.
- **Dashboard**: a Fix / Haunt / Ask switch with a line explaining each mode, Proof and tournament
  controls, proof and tournament cards, haunt findings with "Fix this bug", answers with their call
  flow on the graph, and night shift reports. An empty timeline shows everything the ghost can do,
  each one a click away.
- **Setup view**: the model and fallback chain, which providers have keys, the `doctor` health checks,
  repo memory (read, add and forget notes), and the three GitHub workflows, added in one click.
- **`ghostpatch workflow`** lists, prints or writes (`--write`) the GitHub Actions workflows.
- Test runs GhostPatch starts itself use the project's own Python (its virtualenv, an activated one,
  or `python` on PATH, whichever has pytest), so they work when GhostPatch is installed with pipx.
  A missing test runner is reported as such, never as a failing fix, and `ci-fix` stops with a clear
  message instead of asking the ghost to fix a missing pytest.
- Test files with no tests in them no longer count as a failing proof.
- **`GHOSTPATCH_BASE_URL`** sends the main provider's requests to any OpenAI-compatible server.
- **Verified end to end**: new tests run the real `ghostpatch` command (fix, tournament, haunt, ask,
  ci-fix, doctor, undo) against a fake OpenAI-compatible server, and CI runs the GitHub Action itself.
  The Action's branding icon is fixed (GitHub's Marketplace rejected `tool`).

## 0.6.0: ready for everyone, and built to last on free quotas

**Install from PyPI.** `pipx install ghostpatch` (or `uv tool install ghostpatch`). Releases are
published by GitHub Actions with PyPI trusted publishing. The source package no longer includes
local run data, and the README renders on PyPI. The GitHub Action installs from its own checkout,
so `uses: Nitin23123/GhostPatch@v0.6.0` runs exactly that version.

**Built for free-tier quotas.**
- **OpenRouter** is a new free provider (`OPENROUTER_API_KEY`, default `qwen/qwen3.8-27b:free`).
- **Groq is now the default provider.** Gemini's free tier is down to 20 requests a day for its
  flash model, so it moves to the back of the fallback chain.
- **`ghostpatch init` offers backup providers**, so a used-up daily quota switches provider
  instead of ending the run. `ghostpatch doctor` shows the fallback chain and warns when there is none.
- **Shorter requests.** Every step re-sends the whole conversation, so old tool output was paid for
  again and again. Once a conversation passes about 6k tokens, old long results are cut down to
  their first and last lines (the newest three stay whole). In a test with eight reads of a large
  file, the last request shrank from 98k to 41k characters and the whole run sent 38% less.

**Fixes from a live run against the free models:**
- Edits keep their indentation. Models often send replacement code flush-left; `edit_file` and
  `replace_lines` now indent it to match the code it replaces, and tell the model they did.
- The ghost hears about syntax errors right away: if an edit leaves a Python, JavaScript or
  TypeScript file unparseable, the tool result says where.
- Quota errors are readable: "groq: daily token limit of 500,000 reached; try again in 2m9s"
  instead of the provider's raw JSON. When every provider is used up, the error names them all.
- Switching providers mid-run is now saved with the run, so replays show it.

## 0.5.0: a new dashboard

- A completely rebuilt dashboard, based on a professional design made in Google Stitch: graphite
  surfaces, one mint accent, Geist and JetBrains Mono, and no build step or framework.
- The code graph now shows **files as cards and functions as rows**, laid out by dependency (called
  code on the left, its callers to the right, tests last). Edits, the blast radius, crash paths, new
  code and untested functions each have their own marking. Click any function for details.
- **Dashboard**: session composer with poltergeist rounds, a timeline with per-step timings, inline
  diffs and approval cards, a result card, the verification-quality score, poltergeist rounds and a
  diff viewer with line numbers, plus Share, Undo and Open pull request.
- **Runs**: run history with filters and confidence scores, and a replay scrubber with a live
  blast-radius graph for every step.
- **Insights**: test gaps (select functions and have the ghost write tests), the architecture
  time-lapse with a commit slider, and blast-radius review of local changes or a pull request.
- Works on phones: the layout stacks into cards.
- `safe` approval mode now also recognises test runs through a full path to Python.
- `scripts/demo_server.py` serves the dashboard with a scripted offline model, for UI work and demos.

## 0.4.0: ten new ways to trust (and use) the ghost

- **Poltergeist mode** (`--poltergeist`): after a fix, an adversarial agent that may only write tests
  tries to break it, armed with the diff and the fix's blast radius. If it succeeds, the ghost gets its
  failing tests and fixes the code again.
- **Crash-to-graph tracing**: Python and Node/TypeScript stack traces are mapped onto the code graph.
  Paste one into `fix` or the dashboard and the ghost starts from the crash path; `ghostpatch trace`
  shows it on its own. The dashboard receives a `trace` event to animate.
- **Blast-radius PR review** (`ghostpatch review [PR] [--post]`): maps a change to functions, walks up
  the call graph and flags affected code that no test reaches. Works on uncommitted changes and on any
  GitHub pull request, analysed at the pull request's own version of the code.
- **CI auto-fixer** (`ghostpatch ci-fix`, plus a GitHub Action in `action.yml`): when the tests fail,
  fix the code, re-run the tests independently, then report, push or open a pull request.
- **Run replay and share**: every run is recorded step by step. `ghostpatch share` exports a run as one
  self-contained HTML page with a replay scrubber; the dashboard API serves runs and share pages.
- **Test-gap map** (`ghostpatch gaps [--write-tests N]`): functions no test reaches, and a way to have
  the ghost write tests for them. Graph nodes now carry a `tested` flag.
- **Architecture time-lapse** (`ghostpatch timelapse`): the code graph at each of the last N commits,
  read straight from git, with what was added and removed at each step.
- **Free-model auto-fallback**: when a provider's daily quota runs out mid-fix, GhostPatch switches to
  the next configured free provider and carries on with the same conversation (`GHOSTPATCH_FALLBACK`).
- **Repo memory**: `GHOSTPATCH.md` for team conventions plus facts the ghost learns with its new
  `remember` tool, fed into every run (`ghostpatch memory`).
- **Confidence score**: every fix gets 0-100 from "did the tests pass after the last edit?" and "how much
  of the blast radius do tests actually reach?".
- One shared session runner now powers the CLI, the dashboard, CI and the benchmark.

## 0.3.0: GitHub-native

- `ghostpatch fix https://github.com/owner/repo/issues/42` reads the issue's title, description
  and comments and fixes it. The dashboard accepts issue links too.
- `--pr` opens a pull request when the fix is verified; `ghostpatch pr [RUN]` or the dashboard's
  **Open pull request** button does it for any earlier run. The pull request says `Fixes #42`,
  lists the changed files and explains how the fix was made.
- Only the run's own files are committed, on a new `ghostpatch/issue-42-…` branch. GhostPatch
  refuses if those files changed after the run, or if other changes are already staged, so
  nothing unrelated ever ends up in a pull request.
- Everything goes through the GitHub CLI (`gh`): GhostPatch never handles a GitHub token.
  Public issues can be read without it.

## 0.2.0: a product you can trust with your code

**Safety and control**
- `ghostpatch undo` rolls back every file a run changed, including files it created. It refuses
  to overwrite edits you made after the run unless you pass `--force`.
- Run history: every run is saved under `.ghostpatch/runs/`. See it with `ghostpatch history` or
  in the dashboard's new **Past runs** panel, where any run can be undone with one click.
- Approval modes (`--approve ask|safe|all`, or `GHOSTPATCH_APPROVE`): `safe` runs recognised test
  commands and read-only git commands automatically and still asks for anything else, including
  anything that chains, redirects or substitutes commands.

**Setup**
- `ghostpatch init`: a setup wizard that saves your provider, API key and approval mode to your
  user settings, so one setup works in every repository. Keys are typed into a hidden prompt.
- `ghostpatch doctor`: checks Python, settings, the API key (with a live call), the model, the
  code graph, git and Node.js, and says exactly what to fix.
- Settings are read from the repository's `.env`, the current folder's `.env`, then your user
  settings.

**Quality**
- Continuous integration on Windows, macOS and Linux, Python 3.10 to 3.13, plus a job that builds
  the package and smoke-tests it in a clean environment.
- Git repositories are detected correctly from any subfolder.
- `scripts/screenshot.mjs` captures the dashboard for documentation.
- 89 automated tests.

## 0.1.0: first release

- Autonomous bug-fixing agent with sandboxed file tools and approval-gated commands.
- Living code graph for Python, JavaScript and TypeScript with automatic impact reports.
- Live web dashboard (`ghostpatch serve`).
- Free model providers: Groq, Gemini, Ollama, plus OpenAI.

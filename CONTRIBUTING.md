# Contributing

## Setup

```
python3 -m venv .venv
.venv/bin/python -m pip install -r tests/requirements.txt
```

## Tests

```
.venv/bin/python -m pytest tests -q -n auto --dist worksteal                  # everything, as CI runs it (about 5 minutes on 4 CPUs)
.venv/bin/python -m pytest tests -q -n auto --dist worksteal -m 'not slow'    # the fast tier, verify.fast (about 2 minutes)
```

`-n auto` starts one worker per usable CPU (CPU affinity and the cgroup v2 quota), at most 8, and none on a single CPU (`tests/workers.py`); `PYTEST_XDIST_AUTO_NUM_WORKERS` overrides the number. For one file or `-k`, leave out `-n`; the Docker tests of the verify runner refuse it. With `VERIFY_RUNNER_IMAGE` set, run them separately, without `-n`: `python -m pytest tests -q -k verify_runner`.

`tests/core/test_no_project_words.py` fails if a file contains a project-specific word; keep the text generic.
`tests/core/test_contracts.py` checks the playbooks against the code: every `tld` call parses with the real CLI,
every runtime action is defined in `playbooks/runtime.md`, every role, checklist, stack and policy they name exists,
and no runtime tool or model name appears in the core content. `tests/adapters/claude/test_structure.py` checks the
Claude wrappers and that the `runtime` skill maps every action. A procedure change goes into the playbook, with a test
that runs the code it relies on; there are no sentence-level grep tests.

Test rules:

- `tests/conftest.py` removes `GIT_CONFIG_*` (count, key and value variables), `GH_*`, `CLAUDE_*` and `TLD_*` from
  every test's environment, and points git's global and system config at `/dev/null`.
- A fixture that changes state is function-scoped. `feature_repo` and `main_repo` are shared for speed and are
  read-only: a test that changes their HEAD, config, files or guard state fails at teardown; use `fresh_repo`.
- A timing assertion keeps a wide margin (seconds, not tenths) and says what bound it protects.
- Mark a test that runs a whole controller, installer or acceptance script, waits on purpose, or takes over a second, `@pytest.mark.slow` (markers are strict): `verify.fast` leaves it out, `verify.dod` and CI run it. Every run lists the 20 slowest unmarked tests over 1 second; in CI one over 10 seconds fails (`tests/budget.py`). Do not mark a test of a file named in `tests/mutation/mutants.yaml`: make it faster, because the mutation check skips slow tests; `tests/core/test_mutants_file.py` enforces this and allows two exceptions (`SLOW_IN_MUTATED_FILES`).
- Tests run side by side in several processes: no fixed port or path outside `tmp_path`, no dependence on another test, and test names that are the same in every process (seed a random generator).
- Keep the virtual environment outside directories only root can enter; three install tests run its Python as another user.
- The browser tests (`tests/board_*_check.js`, node with Playwright and Chromium) and the `jq` tests skip when their
  tool is missing, and fail instead when `TLD_REQUIRE_BROWSER=1`, as in CI. Locally: `npm install --prefix
  /tmp/pw playwright@1.63.0`, `/tmp/pw/node_modules/.bin/playwright install chromium`, `NODE_PATH=/tmp/pw/node_modules`.

## Coverage

CI fails when the branch coverage of `src/tld` drops below the floor `fail_under` in `pyproject.toml`
(`[tool.coverage.*]`; 91.3% measured, floor 90). Subprocesses count: `patch = ["subprocess"]` makes coverage
measure every Python child the tests start (`cli/tld`, the hook scripts) through a `.pth` file and an environment
variable, so nothing else is needed. Same command locally:

```
.venv/bin/python -m pytest tests -q -n auto --dist worksteal --cov --cov-report=term       # add --cov-report=html for htmlcov/
```

Raise the floor when coverage rises; never lower it to make a change pass.

## Mutation check

`tests/mutation/run_mutants.py` applies the hand-written mutants of `tests/mutation/mutants.yaml` one at a time to a
copy of the working tree (the guards in `src/tld/guard/`, `src/tld/profile/validate.py`,
`src/tld/plan/manifest.py`) and runs the tests listed for that file; a mutant they do not fail on survives and the
check exits 1. It runs weekly and on demand (`.github/workflows/mutation.yml`), and takes a few minutes locally:

```
.venv/bin/python tests/mutation/run_mutants.py                 # all mutants
.venv/bin/python tests/mutation/run_mutants.py --only SS6 VM1  # some
```

Hand-written mutants rather than a generator such as mutmut: they are the mutations the review found surviving, so
each one stands for a bypass or a validation gap that matters; they run in minutes where a generator makes thousands
of mutants of these modules (the hook tests run real git), and they need no changes to the layout or the imports.
When you fix a survivor, add the test that kills it. When you change the code under a mutant,
`tests/core/test_mutants_file.py` fails until its `old` text matches again; add mutants for new rules.

## Evals

Before and after changing a playbook or command, run:

```
python3 evals/run.py validate
python3 evals/run.py run --dry-run
python3 evals/run.py run --agent stub --repeats 1 --require-pass   # every task with its canned outcome (CI does this)
```

A real run calls the model and costs money (`python3 evals/run.py run --task <id> --repeats 1 --run-ceiling 1.5`);
see [docs/architecture/evals.md](docs/architecture/evals.md). A new task needs a stub (`evals/stubs/<id>.json`).

**Baseline refresh.** `evals/baselines/default.json` records a hash per command over the command file, its playbook
and every file the playbook links. A change to any of them makes `tests/core/test_evals_baseline.py` and
`python3 evals/run.py check-baseline` fail. Re-run the affected tasks and write a new baseline
(`python3 evals/run.py baseline <results.jsonl>`), or, for a change that cannot affect them, refresh the hashes only
(`python3 evals/run.py baseline --refresh-hashes`) and say why in the commit message.

## Versions and releases

There is one version, in `pyproject.toml`, `.claude-plugin/plugin.json` and `src/tld/__init__.py`; they are the same
string (`tests/core/test_repo_release.py`, `tests/adapters/claude/test_structure.py::test_plugin_versions_agree`). A
Claude Project caches the plugin per version, so a change users should get ships as a new version.

To release: run the release skill. It opens the pull request (the changelog heading and the version lines of
`release.version_files`); you merge it, answer one board question and approve the `publish` job once in GitHub. The
manual way still works: in a pull request bump the three to `X.Y.Z` and add a `## [X.Y.Z]` entry to `CHANGELOG.md` (the
test requires one for a release version), merge, then run the workflow `release` (`.github/workflows/release.yml`) on
`main`: a dry run first shows the tag `vX.Y.Z` and the notes (the changelog entry plus the pull requests merged since
the previous tag); unticking `dry_run` publishes. A breaking change to the profile raises the major version, and the
release notes say how to update `tld.version`.

The workflow has two jobs, so the owner token is only in the `publish` job and no third-party build code runs on
that runner; the one approval of a run is the environment `tld-release` on `publish`. `build` (no environment; read,
`checks: read`, plus `packages: write` for the board image; no access to `TLD_RELEASE_TOKEN`) checks that the commit is
green (`publish` checks again), builds the wheel and the sdist, builds the board image for linux/amd64 and linux/arm64 and pushes it to
`ghcr.io/tkcs-lab/tld-board` by digest, without a tag, collects five assets (`tld-X.Y.Z-py3-none-any.whl`,
`tld-X.Y.Z.tar.gz`, `install.sh` and `compose.yaml` stamped with the version and the image digest, and `SHA256SUMS`)
and uploads them as the artifact `release-dist` (kept 14 days). `publish` (`needs: build`, `contents: read` plus
`packages: write` for the image tags, holds the token) downloads it, runs `sha256sum -c SHA256SUMS`, adds the image tags
(the version and `latest`), and only then creates the tag and a draft release with the assets, which it publishes
last, so the release is public complete or not at all. The QEMU binfmt image is pinned by digest in `release.yml`; to refresh it, resolve `docker.io/tonistiigi/binfmt:latest` (the current digest was read through `mirror.gcr.io` and not checked against docker.io) and update the digest by hand. A dry run builds everything, pushes nothing and tags nothing.

One-time steps for the first release: enable release immutability (repository settings, General, Releases) before it,
so assets cannot be replaced after publishing, and make the ghcr package `tld-board` public after the first push
(package settings, Change visibility), or the board installer cannot pull it.

If `publish` fails at `Tag the board image`, at most one of the two image tags exists and no git tag: fix it and run again. If it fails after that step,
`:latest` may be ahead of the last release, and a re-run overwrites it. If the draft release was
created but publishing it failed, re-running the workflow stops at "tag already exists": run only
`gh release edit <tag> --draft=false`. If the release was not created, the error message names the run; fetch
`dist/` with `gh run download <run-id> --name release-dist` and run the printed `gh release create` and
`gh release edit`.

## Adding a hook case

1. Add rows to `tests/core/test_hook_<name>.py` for the hook you changed.
2. Add entries to `evals/adapters/claude/hook_cases.yaml` in the form `{name, tool, input, expect: deny|allow}`. Write a token-shaped string as `@@GH_TOKEN@@`, so no credential-like literal sits in the repository.
3. Run the tests and the evals above.

# tkcs-lab-devflow

`tld`: a project-independent plan, implement and review workflow for coding agents on GitHub. The core is a
Python package with one CLI plus neutral playbooks; the Claude Code plugin `tld` is a thin adapter over it. Every
project fact comes from the project profile `.tld/toolkit.yaml`.

## Layout

- `src/tld/` - the core package (profile, plan, roles, dod, guard, board, ops, schema, templates)
- `cli/tld` - the CLI script (`tld <group> <command>`, `tld migrate`; see [docs/reference/cli.md](docs/reference/cli.md))
- `playbooks/` (with `runtime.md`, `policies/`), `roles/`, `checklists/`, `stacks/` - the neutral procedures and content
- `adapters/claude/` - thin commands and agents, the `runtime` skill (runtime map, levels), hook entries, `mcp.json`
- `.claude-plugin/` - the marketplace and the one plugin `tld`, sourced from the repository root
- `tests/core/`, `tests/adapters/claude/` - pytest; `evals/` - eval harness; `deploy/` - board image, compose file, installer, `deploy/verify-runner/` (verify runner)
- `.github/workflows/` - CI (`test.yml`), `verify-runner-suite.yml`, the weekly mutation check, this repository's `release.yml`
- `.tld/toolkit.yaml` - this repository's own profile; `docs/` - all documentation; `CHANGELOG.md` - per release

## Docs

<!-- tld:reading-guide v1 -->
Take each answer from the first source below that has it, read only the part you need, then stop.

1. A `Read first:` line in your prompt or brief: open those docs first.
2. How it works or how to do something: [docs/README.md](docs/README.md), then only the rows that match.
3. Required behaviour, rules and exact messages: list `openspec/specs/`, then read only the matching `### Requirement` block of `openspec/specs/<capability>/spec.md`.
4. Which parts exist and how they connect: [docs/architecture.md](docs/architecture.md); open `sysml/model/` only to change the model.
5. What changed in a release: [CHANGELOG.md](CHANGELOG.md), only the section you need.
6. The code: search for the symbol, path or exact message text, then read only the lines around each hit.

Do not read every doc. Skip `archive/` directories, the plans under `docs/plans/`, `openspec/changes/` and `sysml/changes/` unless your task names them.
<!-- /tld:reading-guide -->

If you add, move or delete a doc, update its row in the same change.

## Commands

- Tests: `python -m pytest tests -q -n auto --dist worksteal -m 'not slow'` while you work (about 2 minutes on 4 CPUs), without `-m` before you finish (about 5 minutes); Python 3.11+, `tests/requirements.txt`. `/dod` runs the full gate.
- Profile: `cli/tld profile validate .tld/toolkit.yaml`
- Docs index: `cli/tld ops docs-index check --index docs/README.md`
- Evals after a playbook change: `python3 evals/run.py check-baseline`
- Contributor rules, coverage, mutation check, releasing: [CONTRIBUTING.md](CONTRIBUTING.md)

## Rules

- No project-specific words in `src/`, `cli/`, `adapters/`, `.claude-plugin/` or the core content (`tests/core/test_no_project_words.py`).
- No runtime tool or model name in `playbooks/`, `roles/`, `checklists/`, `stacks/`; those live in the adapter.
- Every `tld` call, runtime action, role, checklist and policy a playbook names must exist (`tests/core/test_contracts.py`).
- A new command needs a playbook, a thin wrapper in `adapters/claude/commands/` and its rows in the contract tests.
- One version in `pyproject.toml`, `plugin.json` and `tld.__version__`; a user-visible change gets a CHANGELOG line.
- Keep this file and CLAUDE.md under 60 lines: detail belongs in `docs/`.

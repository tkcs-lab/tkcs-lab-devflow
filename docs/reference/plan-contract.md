# Plan contract (manifest version 2)

One plan format serves the Claude route and the local OpenCode route. Version 2 adds `edit`, `read` and `verify` to every phase, so scopes are derived, not hand-written, and a plan file can be approved and bound to its commit.
Read it when writing, validating or approving a plan. History: [plan 132](../plans/132/plan.md).

## Manifest version 2

`manifest_version: 2` at the top; absent means 1. Each phase adds `edit` (literal files it changes, new files included; each named by `touches`), `read` (literal files to read first, `[]` when none) and `verify` (at least one command entry). Entries of `verify`: `run` (one line, never `dispatch`), optional `cwd` (relative, default `.`), optional `expect_exit` (integer 0 to 125, default 0).

```yaml
manifest_version: 2
phases:
  - id: p1
    touches: [src/demo/**]
    edit: [src/demo/core.py]
    read: [src/demo/settings.py]
    verify:
      - run: .venv/bin/python -m pytest -q -k core
      - run: grep -q missing README.md
        expect_exit: 1
```

A literal path is non-empty, has no surrounding whitespace or non-printable character, has no `*?[`, no leading or trailing `/`, no backslash and no `.`, `..` or empty segment. `tld plan validate-manifest PLAN --base REF` also checks that every `read` file exists at `REF`, is edited by an earlier phase it depends on, or is in the plan's own bundle.

## Validation messages

| Message (`<k>` is `edit` or `read`) | Cause |
| --- | --- |
| `manifest_version must be 1 or 2` | not an integer, a bool, or below 1 |
| `manifest_version <n> is newer than this tld supports (2)` | a newer plan |
| `phase '<id>': '<key>' needs manifest_version: 2` | `edit`, `read` or `verify` in a version 1 plan |
| `phase '<id>': manifest_version 2 needs an edit list` | `edit` missing |
| `phase '<id>': manifest_version 2 needs a read list (it may be empty)` | `read` missing |
| `phase '<id>': edit must not be empty` | empty `edit`, except in the retirement phase |
| `phase '<id>': <k> must be a list of paths` | not a list |
| `phase '<id>': <k> '<path>' is not a literal path` | wildcard, trailing slash, `..`, absolute |
| `phase '<id>': <k> '<path>' is listed twice` | duplicate entry |
| `phase '<id>': edit '<path>' is outside touches` | no `touches` entry names it |
| `phase '<id>': read '<path>' does not exist at the base commit` | with `--base` only |
| `phase '<id>': manifest_version 2 needs at least one verify entry` | `verify` missing or empty |
| `phase '<id>': verify must be a list of mappings` | `verify` is not a list |
| `phase '<id>': verify[<i>] must be a mapping` | entry is not a mapping |
| `phase '<id>': verify[<i>] needs a non-empty run command` | empty or multi-line `run` |
| `phase '<id>': verify[<i>] must not use dispatch` | `run` starts with `dispatch` |
| `phase '<id>': verify[<i>] unknown key '<key>'` | key other than `run`, `cwd`, `expect_exit` |
| `phase '<id>': verify[<i>] cwd must be a relative path inside the repository` | absolute, `..`, backslash, empty, or containing `$`, backtick, `~` or a wildcard |
| `phase '<id>': verify[<i>] expect_exit must be an integer from 0 to 125` | 126 and above are runner errors |

Warnings, never errors: two phases that can run at the same time where one reads what the other edits (the controller runs them one after the other), and a brief that leaves a decision open.

## Scopes: `tld plan scopes PLAN [--base REF] [--repo DIR]`

Prints a JSON object, phase id to `{"edit": [...], "read": [...]}`, sorted and unique, the shape of `implement.py --scopes`. Same plan and base, same bytes; failure prints `plan: <message>` and exits 1.

- Version 2: `edit` and `read` are exactly the phase's lists (a `read` path also in `edit` is dropped). Nothing is defaulted from `touches` or from `Read first:`.
- Version 1 (legacy): `edit` is the literal `touches`; `read` is the literal paths of the `Read first:` line. A glob in `touches` fails with `phase '<id>': touches '<entry>' is not a literal path; use --scopes or rewrite the plan as manifest_version 2`, except in the retirement phase. With `--base`, a `Read first:` path that is absent at REF (and not edited by a phase it depends on) is silently dropped from `read`.

## Phase `verify` trust

`tld plan check-commands` sorts each phase `verify` run after `verify_after_merge`, in phase order, once per `run` and `cwd`, by the same rules, against the main branch's profile. An entry with a `cwd` other than `.` is always unknown and listed as `<run> (cwd: <cwd>)`. `expect_exit` does not change trust. A plan without `verify` entries prints what it printed before.

## Verification rules

Both routes use these rules (`playbooks/implement.md` step 6; the controller's `verify_commands`):

1. Run exactly the listed command, and only when it is trusted or the owner confirmed it.
2. An entry passes only when the command itself exits with its `expect_exit` (default 0): a timeout, an interruption, a kill by signal or a tool failure is a failure whatever `expect_exit` says. For a non-zero `expect_exit` the controller also reads an exit-code marker the command's wrapper wrote in the runner's home, so a runner failure with the same code never passes.
3. Its `cwd` must resolve, symlinks followed, to a directory inside the checkout with no part of its path a symlink, else it fails.

The OpenCode controller runs phase `verify` in the offline runner, on the merged phase commit.

## Plan-file approval and the start from the plan commit

`python3 adapters/opencode/plan.py --approve-plan --project P --state-dir S --branch FEATURE --plan-path <plan_dir>/<n>/plan.md` reads the plan from the pushed feature branch, validates it (with `tracked`), prints the plan, the bundle files with their SHA-256 and every unknown verification command, and asks for the challenge `start <slug> <16 hex>` (8 hex of the candidate SHA-256 it shows, 8 random). Typing it confirms every listed unknown command, so read each one first. Anything else writes no record.

The record is version 2, sealed with the existing HMAC, with `source: plan-file`. It has the fields of a version 1 record plus `plan_path`, `confirmed_commands` (the unknown commands confirmed, verbatim), and in `binding` the `plan_commit`, `plan_sha256` and `manifest_digest`. A plan edit after approval, a different base or a plan commit that does not descend from the base voids it.

`implement.py --approval ID` then starts from a child of the plan commit with the same tree, needs no `--scopes` (derived as above; for a version 2 manifest a scope file must equal the derived scopes), accepts the remote feature branch only while it equals the plan commit, and publishes with a lease on that commit, so a moved branch is never overwritten. The local feature branch must not exist in the controller checkout.

The approval binds the tree difference from the base to the plan commit, not the commits between them. Merge the pull request with squash-merge, so only that approved tree reaches the main branch; the intermediate history of the feature branch (for example a workflow edit that was added and reverted) is not approved.

## Versions

| Version | Where | Rule |
| --- | --- | --- |
| `manifest_version` | plan file | absent is 1; 2 adds `edit`, `read`, `verify`; a tld that does not know a key rejects the plan; a newer tld reads version 1 unchanged |
| approval record `version` | `<state>/<id>.json` | 1 (Plan session) or 2 (plan file); an older tld rejects 2, fail closed; a newer tld still verifies 1 |
| installed tld | `tld.version` in the profile | raised by the release that ships this, not by the plan |

## Native runs

A native run builds one brief per phase and refuses the plan before any ledger unless it holds: exactly one non-empty subsection whose heading ends in `Cross-cutting requirements` (write `None.` to declare none); every plan section a step names as `section N.N` (also `sections N.N, N.N and N.N` and `N.N to N.N`) resolvable in the plan; and, for each `` Scenario `name` `` item in an acceptance list, that scenario in the approved spec files. `/tld:make-plan` does not write the cross-cutting subsection, so add it by hand. See the [native run guide](../guides/opencode-native-run.md#the-phase-brief).

## Limits

- `sysml_change` plans are not approvable with `--approve-plan` yet; use the Claude implement route.
- A version 1 plan whose `touches` hold globs has no scopes derivation; use `implement.py --scopes FILE` or rewrite it as version 2.
- The OpenSpec validator runs in the retirement phase, not at approval.

## Departures from the delivery plan

[The delivery plan](../architecture/opencode-native-delivery.md) lists `phases.py`, `publication.py` and `implement.GitHub` as unchanged or reused; the plan-contract change alters them (the trust sorter, the publish push rule, the expected remote head). Phase `verify` runs on the merged phase commit in the controller's offline runner.

Conflict: the delivery plan makes `edit` and `read` optional and defaults them from literal `touches` and the `Read first:` line. Version 2 requires both, because a derived list changes silently when a brief or glob is edited. The defaults remain for version 1 manifests only. The delivery plan is not edited.

Conflict: the delivery plan accepts only approval record `version` 1. The controller accepts approval record `version` 1 or 2 (`local.SUPPORTED`); version 2 is the plan-file approval.

## MODIFIED Requirements

### Requirement: Trusted verify-after-merge commands
The system SHALL, in `tld plan check-commands PLAN --profile PROFILE`, print JSON with `trusted` and `unknown` lists of the manifest's `verify_after_merge` commands in manifest order, then the `run` command of each phase `verify` entry in phase order, treating a command as trusted only under the rules of the scenarios below. A plan without `verify` entries prints what it printed before.

#### Scenario: Dispatchable workflow
- **WHEN** a command is `dispatch <workflow>` for a workflow in `ci.dispatchable`
- **THEN** it is listed under `trusted`

#### Scenario: Allowed prefix
- **WHEN** a command starts word by word with a `verify.after_merge_allow` prefix, has no shell metacharacter and carries only options the program is known to take safely
- **THEN** it is listed under `trusted`

#### Scenario: Exact profile entry
- **WHEN** a command equals a `verify.fast` or `verify.dod` string entry without a `cwd`
- **THEN** it is listed under `trusted`

#### Scenario: Shell metacharacter
- **WHEN** a command starts with an allowed prefix but contains a shell metacharacter, expansion or an option not known as safe
- **THEN** it is listed under `unknown`

#### Scenario: Bad allow list
- **WHEN** `verify.after_merge_allow` is not a list of strings, or the profile file cannot be read
- **THEN** an error is printed on stderr and the exit code is 1

#### Scenario: Trusted phase verify command
- **WHEN** a phase `verify` entry has no `cwd` (or `.`) and its command is trusted by the rules above
- **THEN** it is listed under `trusted` once, even when several phases or `verify_after_merge` name it

#### Scenario: Unknown phase verify command
- **WHEN** a phase `verify` entry runs a command that no rule trusts
- **THEN** it is listed once under `unknown`, verbatim

#### Scenario: Phase verify entry in another directory
- **WHEN** a phase `verify` entry has a `cwd` other than `.`
- **THEN** it is listed under `unknown` as `<run> (cwd: <cwd>)`, whatever its command, and the same command without that `cwd` keeps its own entry

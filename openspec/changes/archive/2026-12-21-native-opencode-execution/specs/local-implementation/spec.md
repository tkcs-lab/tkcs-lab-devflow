## ADDED Requirements

### Requirement: Explicit native runtime selection
The implement entry SHALL run the native runtime only when asked with `--runtime native`; without it the existing runtime SHALL run unchanged. The native runtime SHALL require an operator configuration outside the checkout and the controller state, SHALL refuse the sandbox and model options of the existing runtime, and SHALL refuse to start unless the installed tld, the installed OpenCode assets and the configured OpenCode version agree and the server answers.

#### Scenario: The default runtime is unchanged
- **WHEN** the entry is started without `--runtime`
- **THEN** it behaves exactly as before

#### Scenario: A mismatched installation is refused
- **WHEN** the tld version, the asset manifest version or the OpenCode version differs from the configuration
- **THEN** the entry stops before it creates a ledger or a worktree and names the mismatch

#### Scenario: An unavailable server is refused
- **WHEN** the configured server does not answer
- **THEN** the entry stops before it creates a ledger or a worktree

### Requirement: Recovery of an interrupted native run
The implement entry SHALL accept `--resume` for a native run whose controller stopped. It SHALL re-verify the approval, the binding and that the feature ref equals the recorded head, mark every attempt left running as abandoned, record its session as an orphan, keep its worktree, and continue every phase that is not integrated with a fresh worktree and a fresh session from the recorded head. A phase SHALL need a human decision after its fourth attempt.

#### Scenario: An interrupted run resumes without reusing a worktree
- **WHEN** a native run was interrupted during a phase and is resumed
- **THEN** the interrupted attempt is recorded as abandoned with its session and worktree kept, and the phase continues in a new worktree and a new session

#### Scenario: A resume refuses a moved feature ref
- **WHEN** the feature ref differs from the recorded head
- **THEN** the resume stops without starting a worker

#### Scenario: The attempt budget is exhausted
- **WHEN** a phase has used four attempts, counting every recorded attempt including one interrupted during preparation
- **THEN** the run stops and asks for a human decision

#### Scenario: Interrupted worktrees are inventoried
- **WHEN** a native run is resumed
- **THEN** every recorded worktree is classified as absent, partial, idle, interrupted or ended, unrecorded directories under the run directory are listed, and none is reused, removed or cleaned

#### Scenario: An interrupted repair needs a human decision
- **WHEN** a run was interrupted during the single final-review repair
- **THEN** the resume refuses and asks for a human decision

#### Scenario: A deterministic stop is not resumed
- **WHEN** a run ended with a human-required stop, a failed gate or a bounded final-review stop
- **THEN** the resume refuses and names the reason

### Requirement: Native execution evidence
For every native attempt the controller SHALL record in the ledger the attempt number, the base commit, the worktree path, the session identifier when one was observed, a typed outcome, the unexpected files and the orphaned sessions, and SHALL append the same correlation facts to an append-only journal beside the ledger before each state change. It SHALL never remove a failed, stale or abandoned worktree.

#### Scenario: Evidence survives a failed attempt
- **WHEN** a native attempt fails, times out or is rejected
- **THEN** the ledger and the journal hold its session when one was observed, its worktree, base and outcome, and the worktree still exists

#### Scenario: An orphan is found by its title
- **WHEN** a session identifier was never recorded for an attempt
- **THEN** the session title on the server starts with `tld-<run id>-<label>`, so the operator finds it by that prefix

### Requirement: Worktree provenance at provisioning time
The controller SHALL record each attempt's worktree label, deterministic path and base in the ledger before the worker is started, so that an attempt interrupted during preparation, execution, integration, final verification, final review or repair still has its record, and the resume SHALL continue automatically only for the cases the plan lists and SHALL require a human decision for every other case.

#### Scenario: Worktree provenance is recorded at provisioning time
- **WHEN** a native attempt is about to start
- **THEN** the ledger holds its planned worktree entry and the attempt's label, title and path before the worker is started

### Requirement: Native role preflight
The native entry SHALL evaluate the roles the approved profile requires at the phase, final and definition-of-done points before any ledger exists, and SHALL refuse a profile that needs a role in edit mode or a role the local route cannot run, without editing the profile.

#### Scenario: A profile that needs an unsupported role is refused
- **WHEN** the approved profile requires a command role or an edit-mode role
- **THEN** the entry stops before it creates a ledger or a worktree and names the role, the point and the mode

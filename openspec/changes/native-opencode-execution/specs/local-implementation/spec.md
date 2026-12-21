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
- **WHEN** a phase has used four attempts
- **THEN** the run stops and asks for a human decision

### Requirement: Native execution evidence
For every native attempt the controller SHALL record in the ledger the attempt number, the base commit, the worktree path, the session identifier, a typed outcome, the unexpected files and the orphaned sessions, and SHALL append the same correlation facts to an append-only journal beside the ledger before each state change. It SHALL never remove a failed, stale or abandoned worktree.

#### Scenario: Evidence survives a failed attempt
- **WHEN** a native attempt fails, times out or is rejected
- **THEN** the ledger and the journal hold its session, worktree, base and outcome, and the worktree still exists

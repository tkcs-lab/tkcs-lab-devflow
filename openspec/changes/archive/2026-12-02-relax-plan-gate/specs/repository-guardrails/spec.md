## MODIFIED Requirements

### Requirement: Plan gate
The system SHALL, unless `hooks.plan_gate.enabled` is false in the resolved profile, deny writes into the repository (write tools, writing Bash commands and the GitHub content-write tools) in a session that no tld command opened, while never blocking a prompt, and SHALL add one sentence of context to a plain prompt in a closed session: writes into the repository are denied, work outside it is not limited, propose a plan or the open command.

#### Scenario: On by default
- **WHEN** the repository has a profile that does not set the gate and a plain session writes a file
- **THEN** the write is denied

#### Scenario: Off by default
- **WHEN** the resolved profile sets `hooks.plan_gate.enabled` to false
- **THEN** all writes are allowed

#### Scenario: No profile
- **WHEN** the repository has no profile
- **THEN** all writes are allowed

#### Scenario: Closed session
- **WHEN** the gate is enabled and no command opened the session, and a Write targets a file in the repository
- **THEN** the write is denied; a write outside the repository or inside the git directory, and a read-only command, are allowed

#### Scenario: Opening
- **WHEN** a prompt starts with a tld command or skill other than the ask and runtime skills (including the open command), or the plan marker exists, or a prompt has a line starting `tld-worker: ` with a session id
- **THEN** the session is open and writes are allowed

#### Scenario: Ask does not open
- **WHEN** a prompt starts with the ask skill
- **THEN** the session stays closed

#### Scenario: Branch switch
- **WHEN** the gate is enabled and the session is closed, and a Bash command is `git checkout <name>` or `git checkout -b <name> [<start>]` where the one word named is plainly a ref (no existing path, no glob or pathspec character, no patch or pathspec-file option)
- **THEN** the command is allowed; `git checkout <ref> -- <path>`, `git checkout <ref> <existing path>`, patch mode, a pathspec file and `git restore <path>` are still denied

#### Scenario: Fail open
- **WHEN** the event has no session id and no marker exists, or the `hooks.plan_gate` section is malformed
- **THEN** the write is allowed (the malformed section shows a notice)

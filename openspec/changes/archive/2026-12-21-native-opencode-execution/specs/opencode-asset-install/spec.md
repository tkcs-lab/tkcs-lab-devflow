## ADDED Requirements

### Requirement: Implementer agent asset
The installer SHALL ship one `tld-implementer` agent whose permissions are generated from a fixed template that allows edits and ordinary commands in its working directory, denies Git commands that write, move or configure a repository, and denies subagents and web access, and the asset check SHALL refuse an implementer whose permissions differ from that template.

#### Scenario: The implementer agent is installed with its template
- **WHEN** the assets are applied
- **THEN** the implementer agent is written with exactly the generated permissions and the check reports it as installed with no problem

#### Scenario: A changed implementer permission is reported
- **WHEN** the implementer agent file in the target differs from the shipped one
- **THEN** the check reports it as modified

### Requirement: Implementer permissions are best-effort
The documentation SHALL describe the implementer permissions as a best-effort defense that matches command text and can be bypassed by alternate invocations, and the controller SHALL NOT rely on them as a security boundary.

#### Scenario: The limits are documented
- **WHEN** the operator guide describes the implementer agent
- **THEN** it states that the Git deny patterns are bypassable and that the owner must accept the observed behavior before a live run

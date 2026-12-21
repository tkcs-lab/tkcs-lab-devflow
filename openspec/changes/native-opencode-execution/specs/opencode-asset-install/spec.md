## ADDED Requirements

### Requirement: Implementer agent asset
The installer SHALL ship one `tld-implementer` agent whose permissions are generated from a fixed template that allows edits and ordinary commands in its working directory, denies Git commands that write, move or configure a repository, and denies subagents and web access, and the asset check SHALL refuse an implementer whose permissions differ from that template.

#### Scenario: The implementer agent is installed with its template
- **WHEN** the assets are applied
- **THEN** the implementer agent is written with exactly the generated permissions and the check reports it as installed

#### Scenario: A changed implementer permission is reported
- **WHEN** the implementer agent file in the target differs from the shipped one
- **THEN** the check reports it as modified

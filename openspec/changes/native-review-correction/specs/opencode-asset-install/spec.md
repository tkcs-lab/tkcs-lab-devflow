## ADDED Requirements

### Requirement: Reviewer agents
The installed assets SHALL hold a read-only reviewer agent and a cloud reviewer agent that denies every tool action including reading files.

#### Scenario: The review agents are installed with their templates
- **WHEN** the assets are applied
- **THEN** both agents exist with exactly their fixed permissions and a changed permission is reported

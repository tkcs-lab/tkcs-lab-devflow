## Purpose

Provide attended Codex Cloud planning through the shared toolkit and hand off independently reviewed work to existing consumers.

## ADDED Requirements

### Requirement: Managed skill lifecycle
A pinned release SHALL supply one centrally registered planning skill backed by its matching shared resources. Installation SHALL preserve unrelated content and refuse unsafe changes.

#### Scenario: Repeat or roll back
- **WHEN** the owner reapplies a verified release or explicitly restores a retained release
- **THEN** the former operation leaves matching bytes unchanged and the latter selects matching tools and skill together

#### Scenario: Incomplete or foreign installation
- **WHEN** verification sees drift, an interrupted operation or another publisher's registration
- **THEN** it reports the condition and refuses activation until repaired without overwriting foreign content

#### Scenario: Remove cleanly
- **WHEN** the owner removes the integration
- **THEN** only unchanged owned resources are removed and local modifications are reported

### Requirement: Trusted project selection
The adapter SHALL bind one project to its live default revision and resolved policy and check the identities, permissions and capabilities available to the task.

#### Scenario: Ambiguous project or unsafe channel
- **WHEN** the request names another project, the base is stale or publication identity cannot be established
- **THEN** the adapter prevents writes and explains the failed check

### Requirement: Attended manual continuation
Only an explicitly capable attended planning session SHALL suspend for manual return. It SHALL preserve the exact questions and decision context and consume a fresh complete owner decision at most once.

#### Scenario: Explicit return
- **WHEN** the owner returns to the same task and answers each required question for the unchanged request
- **THEN** planning continues once at the saved step with no automatic wake

#### Scenario: Invalid return
- **WHEN** the reply is bare, partial, duplicated, conflicting, quoted or stale
- **THEN** it grants no permission and the session reports the unresolved questions or invalidated state

#### Scenario: Authenticated decision takes precedence
- **WHEN** a Board answer races a conversation answer or the owner cancels the outstanding ask
- **THEN** the authenticated answer wins the race and a cancelled ask cannot approve work

### Requirement: Shared planning outcomes
Native invocation, short text and an explicit skill reference SHALL follow the same planning procedure with required independent review and profile-dependent changes.

#### Scenario: Prompt or plan
- **WHEN** the owner requests a small change or a full change
- **THEN** the former yields a single-session prompt and the latter yields a validated version two manifest with its required design artifacts

#### Scenario: Incomplete review
- **WHEN** a mandatory reviewer is missing or a blocking finding remains
- **THEN** the result stays unpublished until correction and successful independent review

### Requirement: Constrained publication and handoff
Publication SHALL reconcile the tracking issue and deliver only the reviewed bundle on its intended feature branch, verify the remote content and actor, and preserve separate implementation authorization.

#### Scenario: Verified publication
- **WHEN** all checks succeed and the verified remote revision contains exactly the reviewed additions
- **THEN** the tracking issue links to the plan and an eligible consumer can request its own approval without conversion

#### Scenario: Revision refused
- **WHEN** implementation has started, the remote moved or unexpected content appears
- **THEN** no overwrite is attempted and the session reports the conflict

#### Scenario: Unconfirmed publication
- **WHEN** the observed actor or remote bytes differ after a write or linking fails
- **THEN** the result identifies any partial effect and withholds a ready handoff

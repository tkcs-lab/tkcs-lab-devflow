# local-implementation Specification

## Purpose

Run an approved multi-phase plan with deterministic local scheduling, integration and publication.

## Requirements

### Requirement: Trusted implementation entry

The controller SHALL accept only a current authenticated local planning approval bound to the repository, exact base, default branch, resolved profile, intended feature branch and plan bundle. It SHALL bind worker edit paths to literal paths inside the approved scopes and apply Phase 4 protections to all imports. Manual-before and phase gates SHALL require explicit attended confirmation.

#### Scenario: Modified approval or unsupported policy

- **WHEN** the approval is modified, stale or unauthenticated, an edit path exceeds approved scope, or configured policy requires an unsupported capability
- **THEN** the controller stops without publishing a branch or pull request.

### Requirement: Local phase execution and evidence

The controller SHALL use the dependency graph and manifest order to select and integrate phases. Ready phases with compatible read and edit paths SHALL run in parallel up to the configured capacity. The controller SHALL record the approval identity, phase states, dependencies, worker identities, bases, result and integration commits, role results, checks, findings and retry decisions in its private ledger. Ordinary coordination SHALL remain local.

#### Scenario: Parallel phase reduction

- **WHEN** two independent phases are ready on a common base and a third requires both
- **THEN** the controller runs the ready workers concurrently, accepts only scope-checked and verified results, integrates in manifest order and starts the dependent phase on the resulting head.

#### Scenario: Rejected proposal and bounded retry

- **WHEN** a result has an out-of-scope edit, cannot be replayed on the current head, or fails applicable checks or roles
- **THEN** it cannot advance the feature branch. The controller may retry once on the current controller head within the same authorization. Exhaustion stops downstream work and keeps unmerged proposals and diagnostics.

### Requirement: Final integrated gates

The controller SHALL use the existing archive and validation operations for declared OpenSpec and SysML changes. The final feature head SHALL pass fast checks, DoD commands, applicable final and DoD roles, docs-index checks where configured, independent final review and applicable operator judgement. A final repair SHALL stay within explicitly assigned paths in the approved phase and the complete final gate SHALL run again. Unsupported required gates SHALL stop publication.

#### Scenario: Approved change retirement

- **WHEN** a plan declares a specification or architecture change
- **THEN** retirement runs after its required predecessors, the active bundle is removed, the approved files are archived, outputs are validated and the controller checks the result against the approved retirement scope.

### Requirement: Single verified publication

After attended publication confirmation the controller SHALL publish only the verified feature head and open one pull request against the trusted default branch. It SHALL request human review and monitor CI by the exact published SHA. It SHALL neither approve the pull request nor merge it. Recovery SHALL reconcile a GitHub result with the ledger before taking further action.

#### Scenario: Interrupted PR creation or review

- **WHEN** a GitHub write has an uncertain outcome
- **THEN** the controller resumes only against the exact repository, branch and head in its ledger, and avoids issuing a second PR creation or review request.

### Requirement: Safe local cleanup

The controller SHALL remove only a controller-owned plumbing worktree containing no work files and phase refs whose expected tips are reachable from its integrated head. It SHALL leave failed, unmerged or unexpectedly changed state available to the operator.

#### Scenario: A phase needs investigation

- **WHEN** its verified proposal was never integrated
- **THEN** the proposal ref and private ledger remain available locally.

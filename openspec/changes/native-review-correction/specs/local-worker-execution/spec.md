## ADDED Requirements

### Requirement: Native correction sessions
A native correction SHALL start a new session in a new worktree unless session resume is enabled and the earlier turn completed, its worktree still has the assigned base and the head has not moved.

#### Scenario: A correction starts fresh unless resume is enabled and safe
- **WHEN** session resume is disabled or any of its conditions does not hold
- **THEN** the correction runs in a new worktree and session, seeded with the rejected files when their paths did not change on the head

## MODIFIED Requirements

### Requirement: Native role support
Under the native runtime the controller SHALL run review roles and the two command roles with the local model, SHALL run the commands of a command role itself, SHALL refuse any role requested in edit mode and SHALL NOT claim full local role compatibility.

#### Scenario: An edit-mode role is refused
- **WHEN** a native job asks for a role in edit mode
- **THEN** the job is refused before any turn starts and the gate does not pass

#### Scenario: A command role runs under the controller
- **WHEN** a native run needs the change report or the dependency audit role
- **THEN** the controller runs the commands, the model reads their results and the controller writes the role report

#### Scenario: A command role that cannot run never passes
- **WHEN** a command fails to run or the answer is not the required structure
- **THEN** the role reports that it was not applicable and the gate does not pass

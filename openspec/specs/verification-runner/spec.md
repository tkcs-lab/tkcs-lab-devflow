# verification-runner Specification

## Purpose
Run one `worker-verify` invocation of the runner contract in a throwaway, confined container on behalf of a controller
that has no container privileges.

## Requirements

### Requirement: Runner invocation contract

The runner SHALL accept the `worker-verify` argument layout, keep the arguments and the passed environment, start the command in the project directory at the same absolute paths, stream its output and return its exit status. It SHALL make the command's file changes under the project and the home visible to the caller before it returns. A runner failure SHALL use an exit status that no expected command status can equal, with a one-line reason.

#### Scenario: A command exits with its own status
- **WHEN** a command writes a marker in its home and exits 3
- **THEN** the runner exits 3 and the caller reads the marker at the same path

#### Scenario: A command exits with the reserved status
- **WHEN** a command itself exits with the status reserved for runner failures
- **THEN** the runner reports an ordinary failure, not the reserved status

#### Scenario: A changed input is visible
- **WHEN** a command changes the content or mode of a project file, or deletes it
- **THEN** the caller sees the change after the runner returns

#### Scenario: An unsupported invocation
- **WHEN** the mode, the argument layout, a path, an environment name or a limit is not supported
- **THEN** the runner starts no container and fails with a reason

### Requirement: Restricted caller

The launcher SHALL accept work only from the one configured controller container with the configured user, and SHALL let the caller choose no image, container option or host path.

#### Scenario: Another process connects
- **WHEN** a process outside the configured container connects to the socket
- **THEN** the launcher refuses it and starts nothing

### Requirement: Verifier confinement

Each invocation SHALL run in a new container with a read-only root, no network beyond its own loopback, no capability, no privilege gain, the configured unprivileged user, and only the invocation's project, home and temporary directory writable.

#### Scenario: Controller files stay out of reach
- **WHEN** a command reads a canary in the controller's private state or opens a connection outside its container
- **THEN** both fail

#### Scenario: Loopback works
- **WHEN** a command serves and connects on 127.0.0.1
- **THEN** the connection succeeds

### Requirement: Enforced limits

The launcher SHALL enforce the requested CPU, memory, process and writable-space limits for the whole invocation, its helper containers included, and the time and output limits, or refuse the request. It SHALL never change a requested limit.

#### Scenario: A limit is exceeded
- **WHEN** a command writes more than the scratch limit, allocates more than the memory limit or creates more processes than allowed
- **THEN** the excess fails and the host and the next invocation are unaffected

#### Scenario: A limit above the administrator's maximum
- **WHEN** a request asks for more than the configured maximum
- **THEN** it is refused

### Requirement: Checked result transfer

The runner SHALL carry only directories, regular files with one link and symbolic links between the caller and the verifier. It SHALL check a whole result before it writes any of it, and SHALL NOT report success after a result it did not apply completely.

#### Scenario: An unsupported file
- **WHEN** a command that would exit 0 leaves a hard link or a special file
- **THEN** the runner applies nothing and fails

#### Scenario: An inconsistent result
- **WHEN** a result holds a duplicate path, a wrong content hash or a path outside its root
- **THEN** the runner writes nothing and fails

### Requirement: One invocation and reliable cleanup

The launcher SHALL run one invocation at a time and SHALL remove its containers and storage after completion, failure, timeout, cancellation and caller loss, before it starts the next. After a restart it SHALL remove leftovers before it accepts work.

#### Scenario: The caller disappears
- **WHEN** the client is killed while a command with a detached child runs
- **THEN** the containers and the volume are removed

#### Scenario: Cleanup cannot be confirmed
- **WHEN** the removal of a container or volume cannot be confirmed
- **THEN** the launcher starts no next invocation and answers with a failure

#### Scenario: The launcher restarts
- **WHEN** the launcher starts and finds containers or volumes it made earlier
- **THEN** it removes them before the first request

### Requirement: Worktree preparation

For a preparation in an implementation worktree the runner SHALL give the command only the ignore rules, the requirements file and a stand-in Git directory, and SHALL take back only the new virtual environment. The environment SHALL work at the same path in another container of the same image.

#### Scenario: A prepared environment is used elsewhere
- **WHEN** a second container with the same image runs a tool of the prepared environment
- **THEN** it runs

#### Scenario: A preparation writes elsewhere
- **WHEN** a preparation changes anything outside the virtual environment or makes a link that leaves it
- **THEN** the runner fails and the worktree is unchanged

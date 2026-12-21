# opencode-asset-install Specification

## Purpose
Install, identify, upgrade, roll back, recover, check and remove the native OpenCode assets of tld in an OpenCode
configuration directory, without changing anything the installer does not own.

## Requirements

### Requirement: Install only namespaced assets
The installer SHALL write only skills, agents and commands whose names start with `tld-`, plus its own manifest, journal, lock and temporary files, in the target configuration directory. It SHALL never change, rename or remove any other file in the target, including the OpenCode configuration file, provider settings, policies, and agents and skills of others. It SHALL never delete a file or folder only because its name looks like an installer file.

#### Scenario: Clean install
- **WHEN** an administrator applies the assets to a configuration directory that holds no tld assets
- **THEN** every tld asset and the manifest are written, the command reports the version, the digest and the number of files written, and it exits 0

#### Scenario: Repeat install changes nothing
- **WHEN** the same version is applied a second time to an unchanged installation
- **THEN** no asset, manifest or journal file is written or touched, the command reports the installation as unchanged and it exits 0

#### Scenario: Other files are preserved
- **WHEN** the target holds other agents, skills, scripts and the OpenCode configuration file
- **THEN** after apply each of those files has the same content, mode and owner as before

#### Scenario: Look-alike files and folders are preserved
- **WHEN** the target holds files that only resemble installer files, such as `.tld-tmp-1`, and empty folders such as `skills/tld-old/`
- **THEN** apply and a later upgrade leave every one of them in place

### Requirement: Refuse collisions before writing
Before it writes anything the installer SHALL refuse the whole apply, name each offending path and write nothing when a path it would write is held by a file it did not install, by an installed file that was changed since, by a symbolic link or by something that is not a regular file, when a directory it would write through is not owned by the running user or is writable by group or others, or when a temporary file of an owned path exists that no pending apply explains.

#### Scenario: Foreign file at an asset path
- **WHEN** a file that the installer did not install exists at the path of a tld asset
- **THEN** apply names the path as foreign, writes nothing, and exits 1

#### Scenario: Modified owned file
- **WHEN** an installed tld asset was edited after it was installed and an apply is run
- **THEN** apply names the path as modified, writes nothing, and exits 1

#### Scenario: Symlink in the way
- **WHEN** an asset path or one of its parent directories inside the target is a symbolic link
- **THEN** apply refuses that path, writes nothing, and exits 1

#### Scenario: Directory not owned or writable by others
- **WHEN** a directory inside the target that apply would write through is owned by another user or is writable by group or others
- **THEN** apply refuses that path, writes nothing, and exits 1

#### Scenario: Singular folder or foreign skill name
- **WHEN** the target holds a `tld-` entry in a singular `agent`, `command` or `skill` folder, or another skill declares a name that starts with `tld-`
- **THEN** apply refuses it as a collision, writes nothing, and exits 1

#### Scenario: Unexpected temporary file
- **WHEN** a temporary file of an owned path exists and no pending apply lists that path
- **THEN** apply refuses it, writes nothing and exits 1

#### Scenario: Temporary file that no interrupted write left
- **WHEN** a file with a reserved temporary name exists that is not a regular file with one link, owned by the running user, with a mode within 0644 that keeps owner read and write and no larger than the metadata limit
- **THEN** apply and remove keep it byte for byte, name it, tell the administrator to inspect and remove it by hand, write nothing and exit 1; a leftover with those marks is deleted and the run completes

### Requirement: Reserve the tld namespace for collision detection
The installer SHALL reserve the names that start with `tld-` in the skills, agents and commands folders, and the same names in the singular `skill`, `agent` and `command` folders. Apply SHALL refuse any entry in the reserved names that no valid manifest or journal lists. Check and remove SHALL use the same definition of the reserved names. Membership in the reserved names alone SHALL never be treated as ownership for deletion.

#### Scenario: Unlisted entry in the reserved namespace
- **WHEN** the target holds a file such as `agents/tld-x.md` that no manifest lists and that is not an asset of the applied version
- **THEN** apply refuses it, check reports it as unlisted, and remove leaves it in place without deleting it and without failing

### Requirement: Identify the installed version
The installer SHALL report the installed tld version and asset digest from the manifest, and SHALL verify each owned file against its recorded hash. A strict check SHALL fail when the running tld version differs from the installed asset version.

#### Scenario: Version is reported
- **WHEN** check runs on a complete, unmodified installation
- **THEN** it prints the installed version, the digest and the number of files, and exits 0

#### Scenario: Running version differs
- **WHEN** the running tld version differs from the installed asset version
- **THEN** check prints a note naming both versions and still exits 0 when the files match the manifest

#### Scenario: Strict check fails on a version mismatch
- **WHEN** the running tld version differs from the installed asset version and check runs with the strict option
- **THEN** check reports the mismatch as a problem and exits 1

### Requirement: Upgrade and rollback
Applying a newer version SHALL replace the owned files that changed, add new ones and remove owned files that the new version no longer contains. Applying an older version SHALL be refused unless the administrator asks for a downgrade explicitly; with that request it SHALL behave like an upgrade. Replacing one file SHALL be atomic; installing the whole set SHALL be recoverable but not atomic.

#### Scenario: Upgrade drops removed files
- **WHEN** a version is applied whose asset set no longer contains a file of the installed version
- **THEN** that file is removed, changed files are replaced, folders that held only removed files are removed when empty, and the manifest names the new version

#### Scenario: Downgrade needs a flag
- **WHEN** an older version is applied without the downgrade flag
- **THEN** apply refuses, writes nothing and exits 1; with the flag it installs the older version

### Requirement: Recover an interrupted apply
Before it changes any asset, apply SHALL record the previous and the intended state in a journal, and SHALL remove the journal only after the new manifest is written. Check SHALL report a journal as a problem. A later apply of the same version and digest SHALL complete the change, including when only the journal removal is left; an apply of a different version or digest, or of the previous version, SHALL be refused while the journal exists.

#### Scenario: Interrupted apply is visible
- **WHEN** an apply stopped after some files were written
- **THEN** check reports the pending apply with its from and to versions and exits 1

#### Scenario: Rerun completes it
- **WHEN** the same apply is run again after an interruption
- **THEN** it completes, the files match the new manifest, the journal is gone and check exits 0

#### Scenario: Interrupted after the new manifest
- **WHEN** an apply stopped after the new manifest was written and before the journal was removed
- **THEN** check reports the pending apply, and rerunning the same apply removes the journal without writing any asset

#### Scenario: Another version cannot jump over it
- **WHEN** an apply of a different version or digest, or of the previous version, runs while a journal exists
- **THEN** it refuses, writes nothing and exits 1

### Requirement: Validate recovery metadata
The manifest and the journal SHALL be validated completely (schema, owned paths, hashes, digests and the list of removals) before they are trusted. An owned path has no dot or dot-dot component and no trailing newline, and the schema version SHALL be an integer. A journal SHALL be accepted only when the installed manifest equals its previous state or its intended state.

#### Scenario: Inconsistent recovery metadata is refused
- **WHEN** the journal or the manifest is malformed, lists a path that is not an owned asset, has a digest that does not match its files, or the journal's previous state matches neither the installed manifest nor its intended state
- **THEN** apply, check and remove refuse to trust it, write nothing and report the problem

### Requirement: Serialize writers
Apply and remove SHALL hold one exclusive lock in the target for their whole preflight and execution. A held lock SHALL refuse a second writer. A lock left by a process that is gone on the same host SHALL be overridden only when the administrator explicitly asks for it. Check SHALL never write and SHALL report an existing lock, and any pending journal, as a problem.

#### Scenario: Second writer is refused
- **WHEN** an apply or remove runs while another process holds the lock
- **THEN** it refuses with the holder's process and host, writes nothing and exits 1

#### Scenario: Stale lock needs an explicit break
- **WHEN** the lock names a process on this host that is no longer running
- **THEN** apply and remove refuse and say how to override; with the explicit option they proceed, and a lock of a running process, of another host or an unreadable lock is never overridden

#### Scenario: Check never reports a partial state as healthy
- **WHEN** an apply or remove is running, was killed, or left a journal
- **THEN** check reports the lock or the pending apply as a problem and exits 1

### Requirement: Remove only what it owns
Remove SHALL delete only the files listed in the manifest whose content still matches their recorded hash, then the empty folders that held them, then the manifest. A changed owned file SHALL be kept and reported. Reserved-namespace entries that no manifest lists SHALL be left in place. Remove SHALL refuse while an apply is pending and SHALL not suggest that applying another version avoids that.

#### Scenario: Remove keeps unrelated files
- **WHEN** remove runs on a target that also holds other agents, skills and configuration
- **THEN** every tld asset and the manifest are gone, every other file is unchanged, and it exits 0

#### Scenario: Modified file is kept
- **WHEN** an owned file was edited after install and remove runs
- **THEN** that file is kept and named, the manifest lists only the kept files, and remove exits 1

#### Scenario: Journal that disagrees with the manifest
- **WHEN** a well-formed journal matches neither state of the installed manifest and remove runs
- **THEN** remove reports unreadable metadata instead of a pending apply, deletes nothing and exits 1

#### Scenario: Remove refuses while an apply is pending
- **WHEN** a journal exists and remove runs
- **THEN** remove refuses, deletes nothing and tells the administrator to finish the pending apply with the same version

### Requirement: Read-only inspection and safe targets
Check SHALL never write and SHALL work on a read-only target. Apply and remove SHALL refuse a target that is not a writable directory owned by the user who runs them, and a target that is a symbolic link.

#### Scenario: Check on a read-only tree
- **WHEN** check runs on an installation mounted read-only
- **THEN** it reports the same result as on a writable tree and writes nothing

#### Scenario: Apply on a read-only tree
- **WHEN** apply runs on a read-only target
- **THEN** it reports that the target is not writable, writes nothing and exits 1

#### Scenario: Target is a symlink
- **WHEN** the target directory given to apply or remove is a symbolic link
- **THEN** it refuses, writes nothing and exits 1

### Requirement: Writer ownership for apply and remove only
Apply and remove SHALL require writer ownership: every directory they write through is owned by the running user and not writable by group or others. Check SHALL NOT require ownership: it SHALL accept a directory owned by another user, such as an administrator, when it is not writable by group or others, and SHALL still report a symbolic link, a non-directory or a directory writable by group or others below the target.

#### Scenario: Check of an administrator-owned tree by another user
- **WHEN** check runs as an unprivileged user on an installation whose directories belong to the administrator and are not writable by group or others
- **THEN** it reports no ownership problem and exits 0 when the files match the manifest, while apply and remove run by that user refuse and write nothing

### Requirement: Agents carry fixed permissions
Every installed role agent SHALL carry a fixed permission list: review roles deny editing, shell and network access except an exact list of read-only shell commands; roles that edit or run commands ask before each edit or command. No installed agent SHALL name a model, so each runs on the configuration's default model; the installer SHALL make no claim about which model that is.

#### Scenario: Read-only role agent
- **WHEN** a review role agent is installed
- **THEN** its permissions deny edit, execute, subagent and web access and allow only the exact read-only shell commands

#### Scenario: Edit role agent asks
- **WHEN** a role agent that edits files is installed
- **THEN** its permissions ask before every edit, command and shell call and deny subagent and web access

#### Scenario: No model line
- **WHEN** any tld agent is installed
- **THEN** it names no model

### Requirement: Ship the content with the package
The released package SHALL carry the playbooks, role cards, checklists, stack guides and OpenCode asset sources, so that the installer builds the same assets from an installed package as from a checkout.

#### Scenario: Wheel carries the content
- **WHEN** the package is built
- **THEN** it contains every tracked playbook, role card, checklist, stack guide and OpenCode asset source, and assets built from it equal those built from the checkout

### Requirement: Runtime behaviour is gated on live acceptance
Static and unit tests prove only the generated agent, skill and command text, not that OpenCode enforces the permissions, discovers the skills and commands or keeps a review agent read-only. Those SHALL be verified on the deployed OpenCode runtime (live acceptance steps 6 and 7 and the `$ARGUMENTS` check of the install guide) before R4.3 execution is authorized.

#### Scenario: Live acceptance not yet passed
- **WHEN** steps 6 or 7 or the `$ARGUMENTS` check of the live acceptance have not passed on the deployed runtime
- **THEN** the permissions, discovery and read-only reviewer behaviour count as unverified and R4.3 execution is not authorized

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

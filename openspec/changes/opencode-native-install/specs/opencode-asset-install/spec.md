## Purpose

Install, identify, upgrade, roll back, recover, check and remove the native OpenCode assets of tld in an OpenCode
configuration directory, without changing anything the installer does not own.

## ADDED Requirements

### Requirement: Install only namespaced assets
The installer SHALL write only skills, agents and commands whose names start with `tld-`, plus its own manifest and
journal, in the target configuration directory. It SHALL never change, rename or remove any other file in the
target, including the OpenCode configuration file, provider settings, policies, and agents and skills of others.

#### Scenario: Clean install
- **WHEN** an administrator applies the assets to a configuration directory that holds no tld assets
- **THEN** every tld asset and the manifest are written, the command reports the version, the digest and the number of files written, and it exits 0

#### Scenario: Repeat install changes nothing
- **WHEN** the same version is applied a second time to an unchanged installation
- **THEN** no file is written or touched, the command reports the installation as unchanged and it exits 0

#### Scenario: Other files are preserved
- **WHEN** the target holds other agents, skills, scripts and the OpenCode configuration file
- **THEN** after apply each of those files has the same content, mode and owner as before

### Requirement: Refuse collisions before writing
The installer SHALL check every path it would write before it writes anything. When a path is held by a file it did
not install, by an installed file that was changed since, by a symbolic link or by something that is not a regular
file, it SHALL refuse the whole apply, name each such path and write nothing.

#### Scenario: Foreign file at an asset path
- **WHEN** a file that the installer did not install exists at the path of a tld asset
- **THEN** apply names the path as foreign, writes nothing, and exits 1

#### Scenario: Modified owned file
- **WHEN** an installed tld asset was edited after it was installed and an apply is run
- **THEN** apply names the path as modified, writes nothing, and exits 1

#### Scenario: Symlink in the way
- **WHEN** an asset path or one of its parent directories inside the target is a symbolic link
- **THEN** apply refuses that path, writes nothing, and exits 1

#### Scenario: Singular folder or foreign skill name
- **WHEN** the target holds a `tld-` entry in a singular `agent`, `command` or `skill` folder, or another skill declares a name that starts with `tld-`
- **THEN** apply refuses it as a collision, writes nothing, and exits 1

### Requirement: Identify the installed version
The installer SHALL report the installed tld version and asset digest from the manifest, and SHALL verify each owned
file against its recorded hash.

#### Scenario: Version is reported
- **WHEN** check runs on a complete, unmodified installation
- **THEN** it prints the installed version, the digest and the number of files, and exits 0

#### Scenario: Running version differs
- **WHEN** the running tld version differs from the installed asset version
- **THEN** check prints a note naming both versions and still exits 0 when the files match the manifest

### Requirement: Upgrade and rollback
Applying a newer version SHALL replace the owned files that changed, add new ones and remove owned files that the new
version no longer contains. Applying an older version SHALL be refused unless the administrator asks for a downgrade
explicitly; with that request it SHALL behave like an upgrade.

#### Scenario: Upgrade drops removed files
- **WHEN** a version is applied whose asset set no longer contains a file of the installed version
- **THEN** that file is removed, changed files are replaced, and the manifest names the new version

#### Scenario: Downgrade needs a flag
- **WHEN** an older version is applied without the downgrade flag
- **THEN** apply refuses, writes nothing and exits 1; with the flag it installs the older version

### Requirement: Recover an interrupted apply
Before it writes any asset, apply SHALL record the intended change in a journal, and it SHALL remove the journal only
after the new manifest is written. Check SHALL report a journal as a problem. A later apply of the same version and
digest SHALL complete the change; an apply of a different version or digest SHALL be refused while the journal exists.

#### Scenario: Interrupted apply is visible
- **WHEN** an apply stopped after some files were written
- **THEN** check reports the pending apply with its from and to versions and exits 1

#### Scenario: Rerun completes it
- **WHEN** the same apply is run again after an interruption
- **THEN** it completes, the files match the new manifest, the journal is gone and check exits 0

#### Scenario: Another version cannot jump over it
- **WHEN** an apply of a different version or digest runs while a journal exists
- **THEN** it refuses, writes nothing and exits 1

### Requirement: Remove only what it owns
Remove SHALL delete only the files listed in the manifest whose content still matches their recorded hash, then the
empty directories it created for them, then the manifest. A changed owned file SHALL be kept and reported.

#### Scenario: Remove keeps unrelated files
- **WHEN** remove runs on a target that also holds other agents, skills and configuration
- **THEN** every tld asset and the manifest are gone, every other file is unchanged, and it exits 0

#### Scenario: Modified file is kept
- **WHEN** an owned file was edited after install and remove runs
- **THEN** that file is kept and named, the manifest lists only the kept files, and remove exits 1

### Requirement: Read-only inspection and safe targets
Check SHALL never write and SHALL work on a read-only target. Apply and remove SHALL refuse a target that is not a
writable directory owned by the user who runs them, and a target that is a symbolic link.

#### Scenario: Check on a read-only tree
- **WHEN** check runs on an installation mounted read-only
- **THEN** it reports the same result as on a writable tree and writes nothing

#### Scenario: Apply on a read-only tree
- **WHEN** apply runs on a read-only target
- **THEN** it reports that the target is not writable, writes nothing and exits 1

#### Scenario: Target is a symlink
- **WHEN** the target directory given to apply or remove is a symbolic link
- **THEN** it refuses, writes nothing and exits 1

### Requirement: Agents carry fixed permissions
Every installed role agent SHALL carry a fixed permission list: review roles deny editing, shell and network access
except an exact list of read-only shell commands; roles that edit or run commands ask before each edit or command. No
installed agent SHALL name a model.

#### Scenario: Read-only role agent
- **WHEN** a review role agent is installed
- **THEN** its permissions deny edit, execute, subagent and web access and allow only the exact read-only shell commands

#### Scenario: Edit role agent asks
- **WHEN** a role agent that edits files is installed
- **THEN** its permissions ask before every edit, command and shell call and deny subagent and web access

#### Scenario: No model line
- **WHEN** any tld agent is installed
- **THEN** it names no model, so it runs on the configuration's default model

### Requirement: Ship the content with the package
The released package SHALL carry the playbooks, role cards, checklists, stack guides and OpenCode asset sources, so
that the installer builds the same assets from an installed package as from a checkout.

#### Scenario: Wheel carries the content
- **WHEN** the package is built
- **THEN** it contains every tracked playbook, role card, checklist, stack guide and OpenCode asset source, and assets built from it equal those built from the checkout

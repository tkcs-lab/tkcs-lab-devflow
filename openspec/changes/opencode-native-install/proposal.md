## Why

OpenCode can use tld today only through the legacy adapter installer, which is not versioned, cannot be rolled back
and is not built from the shipped package. Issue 133 (R4.2) asks for a reproducible native installation of tld
assets in an existing OpenCode configuration that preserves every asset, provider and policy it does not own, and
that an administrator can install, identify, upgrade, roll back, recover and remove. It is the foundation of the
native execution controller in R4.3, which is not part of this change.

## What Changes

- `tld install opencode apply|check|remove --target <dir>` installs, checks and removes a fixed set of namespaced
  OpenCode assets (skills, agents and commands whose names start with `tld-`) in a configuration directory.
- The installation is described by a manifest that names the tld version, a digest of the asset set and the hash
  of every owned file; an interrupted apply leaves a journal that the next apply completes.
- Collisions with files the installer does not own are refused before anything is written.
- The installed role agents carry fixed permissions and never name a model.
- The released package carries the playbooks, role cards, checklists, stack guides and OpenCode assets, so the
  installer works from an installed package and not only from a checkout.

## Capabilities

### New Capabilities

- `opencode-asset-install`: install, identify, upgrade, roll back, recover, check and remove the native OpenCode
  assets of tld.

### Modified Capabilities

None.

## Impact

A new command group in the command line, new package content in the released wheel, new OpenCode asset sources,
and a deployment runbook. The legacy OpenCode adapter, its installer, the Claude plugin and the release installer
script are unchanged.

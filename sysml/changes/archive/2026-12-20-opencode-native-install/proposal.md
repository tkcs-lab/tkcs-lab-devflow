# opencode-native-install

## Why

Issue 133 (R4.2) gives OpenCode a native, reproducible tld installation. The tld library gains one component that
builds the namespaced OpenCode assets from the shipped content and installs, checks and removes them in a
configuration tree that an administrator owns.

## What Changes

- New part def `Core::OpenCodeAssets`: builds the `tld-` skills, agents and commands from the shipped playbooks,
  roles and adapter assets; applies them with a manifest, collision checks and a recoverable journal; checks and
  removes them.
- New dependency `Core::Cli` to `Core::OpenCodeAssets`: the `tld install opencode` commands.
- New dependency `Core::OpenCodeAssets` to `Adapter::Playbooks`: the assets are rendered from the playbooks, role
  cards, checklists and stack guides.

## Impact

`sysml/model/core.sysml`, and the drawn `docs/architecture.md` and `docs/architecture.svg` at archive time. No
component is removed; the legacy OpenCode adapter and the Claude adapter are unchanged.

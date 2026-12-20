# Deviations: opencode-native-install

Written by the implement orchestrator after each phase merge; workers never edit this file.
Every deviation from the plan is listed under its phase. "None." means the phase followed the plan.

## p1-packaging

- worker: read_tree skips symlinks (security reviewer suggestion), with an extra test; worker also installed wheel in its venv
- review: diff reviewed: inside touches, no protected paths

## p2-test-path

- worker: plan says 23 shim tests; the checkout has 33 because hook_cases.yaml holds 31 cases not 21, so the matching-rule test asserts 33
- retry: worker was blocked on the stale count; orchestrator told it to assert the observed count

## p3-assets

- worker: OWNED is stricter than the plan section 3.3 regex (no dot or dot-dot components, no trailing newline) after a security reviewer finding; plan text 3.3 needs the same fix and p4 to p6 must use assets.OWNED and keep paths under the target
- review: diff reviewed: inside touches, no protected paths; full suite green after merge

## p4-meta-lock

- worker: meta.py imports assets.OWNED (stricter than plan 3.3) with extra negative path cases; reason texts for empty or non-object files and some file-level failures worded by the worker because 3.3 gives none; schema must be a real int
- review: diff reviewed: inside touches, no protected paths; full suite green after merge

## p5-apply

- worker: check_parents runs before every write, delete and rmdir and also refuses an ancestor not owned by the running user or writable by group or others (not in plan 3.4); a path that is an ancestor of another path in the old, new or journal set is refused as a file and a folder under one name
- worker: ApplyPlan has extra field pending and a noop property; fchmod instead of chmod; journal removing is from minus to; foreign skill name reason is literal text; tree.py is 468 lines, over the 450 guideline, from security hardening
- review: diff reviewed: inside touches, no protected paths; full suite green after merge

## p6-state-cli

- worker: remove binds a valid journal to the manifest before refusing as pending, so a disagreeing journal reads as unreadable; untrusted strings escaped with the tree safe helper instead of repr; check test split in two and a subprocess CLI test added; two read-only tests skip when run as root
- review: diff reviewed: inside touches, no protected paths; full suite green after merge

## p7-retire

- worker: runbook says the directories inside the target (skills, agents, commands, tld skill folders) must be owned and not group or world writable, which is what tree.check_parents checks; spec delta reconciled before archive (directory ownership refusal, stricter owned-path rule, remove reports unreadable metadata on a disagreeing journal); sysml delta needed no edit
- worker: runbook restore and backup commands hardened after three security review passes; restore needs a backup holding a manifest, so first release uses uninstall; runbook is 249 lines
- review: diff reviewed: inside touches, no protected paths; spec and sysml archive moves checked; full suite green after merge

## Final review

- None.

## Finishing

- final: scope disposition: no phase changed a path outside its touches, so nothing was accepted or reverted
- final: plan section 3.3 text is stale: the owned-path rule in assets.OWNED is stricter (no dot or dot-dot component, no trailing newline); the plan file was not edited
- final: fix round: 24 fixed, 5 declined
- final: fix round declines: F11 is the plan own verbatim command text, F25 and F26 need a live OpenCode 2.6.4 (live acceptance step 7), F28 and F29 name no repository path; F5 needed a second commit (folder flock) after the new race test found two holders

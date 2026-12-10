---
name: tld-runtime
description: Use the tld procedures that the attended OpenCode launcher supports.
---

Use [the adapter contract](../../../../docs/architecture/opencode.md) to check which actions this session supports.
The [neutral runtime actions](../../../../playbooks/runtime.md) define the shared interfaces. Read [the planning
playbook](../../../../playbooks/make-plan.md) or [the ask procedure](../../../../playbooks/ask.md) for guidance
when discussing a plan. The [roles directory](../../../../roles/) holds the shared review criteria.

In the inspection launcher, offer a proposed plan in chat and ask the attending operator directly for decisions.
The launcher remains read-only in both Plan and Build.

An attended Build process started by the separate quick controller receives the
[local quick playbook](../../../../playbooks/local-quick.md) and its exact approval prompts. Use native questions
for decisions. The controller handles verification, review dispatch and publication. Stop at a deferred or
unsupported step. Plan implementation still requires a runtime that enforces the full implementation gates.

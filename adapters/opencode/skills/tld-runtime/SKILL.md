---
name: tld-runtime
description: Use the tld planning and review references in an attended, read-only OpenCode session.
---

Use [the adapter contract](../../../../docs/architecture/opencode.md) to check which actions this session supports.
The [neutral runtime actions](../../../../playbooks/runtime.md) define the shared interfaces. Read [the planning
playbook](../../../../playbooks/make-plan.md) or [the ask procedure](../../../../playbooks/ask.md) for guidance
when discussing a plan. The [roles directory](../../../../roles/) holds the shared review criteria.

Offer a proposed plan in chat. Ask the attending operator directly when a decision is needed. Stop at a step
that depends on a deferred or unsupported action. In particular, keep implementation and review dispatch with
the operator. The `/quick` and `/implement` procedures require a runtime that can enforce their gates.

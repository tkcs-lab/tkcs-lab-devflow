---
description: "Open the plan gate for this session without a plan, for an operational or one-off task the owner asks for in the arguments (a branch delete through git-ops, a clone, an issue); nothing is planned, reviewed or merged"
argument-hint: "<what to do>"
---

Follow `${CLAUDE_PLUGIN_ROOT}/playbooks/open.md` with these arguments:

$ARGUMENTS

Load the `tld:runtime` skill first and map every runtime action the playbook names with it; the playbook's
`tld ...` commands run as `"${CLAUDE_PLUGIN_ROOT}/cli/tld" ...`. Read the playbook and the policies it links in
full before the first step.

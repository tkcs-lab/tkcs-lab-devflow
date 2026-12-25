# Deviations: verify-runner

Written by the implement orchestrator after each phase merge; workers never edit this file.
Every deviation from the plan is listed under its phase. "None." means the phase followed the plan.

## p1-wire-request

- worker: The worker did not finish the full test suite; the post-merge checks cover it
- worker: The 16 MiB log limit test uses an example configuration held in the test support file; the phase that adds the real example file should point the test at it
- worker: Stricter than the plan after security review: HOME and TMPDIR required, uid and gid at least 1, empty frame types carry no payload, paths at most 4096 bytes
- worker: Left as plan 3.3 words it: one argv entry of 131072 bytes or more passes validation; the engine must turn start errors into engine errors
- worker: For later phases: refuse duplicate header keys and decode errors, refuse overlapping mount targets and roots, cut relayed reasons to one printable line
- review: The Plan-Phase line of the phase tip commit is outside the git trailer block; the merge commit carries the trailer
- review: Merge pushed before the post-merge checks finished, at the request of the unpushed-commits hook
- review: The post-merge run of the p1-only merge ran in a temporary worktree an unprivileged user cannot enter, and three install tests failed for that reason; the run of the following merge, which holds it, passed in full

## p2-tree-holder

- pending

## p3-engine

- pending

## p4-launcher

- pending

## p5-client

- pending

## p6-docker-tests

- pending

## p6b-docker-limits

- pending

## p7-deploy

- pending

## p8-acceptance

- pending

## p9-pytest-scratch

- worker: The worker ran the full suite with the system python, where two wheel build tests errored; the post-merge checks cover it
- review: Merge pushed before the post-merge checks finished, at the request of the unpushed-commits hook

## p10-retire

- pending

## Final review

- pending

## Finishing

- pending

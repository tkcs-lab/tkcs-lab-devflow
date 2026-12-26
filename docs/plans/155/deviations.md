# Deviations: fast-tests

Written by the implement orchestrator after each phase merge; workers never edit this file.
Every deviation from the plan is listed under its phase. "None." means the phase followed the plan.

## p1-parallel

- worker: Beyond the brief, the shared-repository check also compares the bytes of state files directly in .git/tld, and tests/workers.py parses with isdecimal(); both follow the findings of the first security review.
- review: The worker made those changes after its security review and relabelled the report line from adhoc to implement_phase; the orchestrator re-ran the security review on the final head.
- review: Non-blocking: state files in subdirectories of .git/tld are compared by mode, size and mtime only, not by content, although the code comment reads as covering them.

## p2-hot-spots

- review: Non-blocking: the new probe test reads the hold probe STARTED line without a time limit, so a probe that hit its deadline could stall the test for minutes before it fails; it cannot pass falsely.

## p3-tiers

- None.

## p4-commands

- review: Non-blocking: the tests for the two pass floors of the runner-suite judge also break the totals check, so removing a floor would leave them green.
- review: Non-blocking: the judge reads only the last summary line of a section, and its totals check relies on the deselected count, which pytest prints only without xdist workers, as on the one-CPU runner.

## p5-retire

- worker: The worker commit names no model in its Co-Authored-By line, and its security review ran on the working tree just before the commit.
- conflict: Release 2.4.0 reached main during the run; merging it put the two new changelog entries under the released version, so the orchestrator moved them back under Unreleased.

## Final review

- pending

## Finishing

- pending

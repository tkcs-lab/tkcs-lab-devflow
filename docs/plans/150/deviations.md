# Deviations: native-worker-reliability

Written by the implement orchestrator after each phase merge; workers never edit this file.
Every deviation from the plan is listed under its phase. "None." means the phase followed the plan.

## p1-verify-seed

- review: a preparation script that changes a tracked file fails the check as verification changed its inputs, not as a stop for a human; four security findings are left for later phases or the final review
- retry: sent back once to add the missing test that a failed or timed-out preparation is never retried

## p2-seed-tooling

- worker: beyond the plan text after security review: prepare-env needs a fresh .venv and accepts only plain ASCII requirement lines, and check refuses a profile without verify commands
- review: the last commit eaee311 came after the last security-reviewer run and the role was not rerun; the orchestrator read that diff; the worker had no clean full suite run, the orchestrator ran it on the merge: 9678 passed, 16 skipped

## p3-worktree-env

- scope: outside the phases, at the owner request: the interrupted-resume tests in tests/adapters/opencode/test_native_entry.py failed when pytest was started with an ignored SIGINT; fixed in the test helper and merged into the feature branch, full suite 9679 passed
- review: after four security review rounds the worktree preparation stop shows only the exit code, never script output; the same helper now also scans and limits the stderr shown by the verification check path from p1; a split credential can still show there and in verify_seed check, left for the final review
- review: the worker had one full run hang in a native resume test and ran the suite in two parts; the orchestrator full run on the merge passed: 9693 passed, 16 skipped

## p4-turn-identity

- review: the model check also covers a completed compaction message that names a model, and a recorded stop or a rejected_capability turn blocks resume; both came from the security review and go beyond section 3.3; a compaction with no model and a failed compaction are not checked

## p5-progress-core

- worker: the monitor also treats patch, apply_patch and multiedit as write tools, folds tool name case, and counts writes without a path field as unchecked_writes; section 3.6 names only edit and write
- review: the worker did not finish the full test suite; the orchestrator ran it on the merge: 9609 passed, 16 skipped

## p6-observe

- worker: native.py calls process.run with watch directly instead of opencode_run.run_turn, which is outside the phase touches; supervision facts in native_preflight and capability_violation in POSSIBLY_ACTIVE are left for later phases
- review: the full suite took 15 minutes on the merge instead of 11, mostly the new joined native tests (the native selection went from 2.5 to 6 minutes); two security review rounds each found one blocking finding before the third passed
- review: inspect_compactions is judged when a turn ends, not while it runs, because the compaction count comes from the export; stream compaction errors are a separate compaction_errors counter

## p7-settlement

- worker: three existing stop assertions changed because an unsettled turn now sets a stop; no outcome assertion changed; a cancelled turn takes one export sample, where section 3.5 says polling ends at once
- review: three non-blocking security findings left: the outcome and time checks of settlement, confirm not requiring settled, and rejected_capability not being settlement-checked; the full suite took 16 minutes 24 seconds, mostly five joined native tests of about 55 seconds each
- scope: out-of-plan fix at the owner request: two flaky board tests; the board server now frees the report upload slot before it writes the reply (product code, needs a changelog Fixed entry); the full run on the merge had one other timing failure in a supervision symlink test, fixed in its own session

## p8-enforce-budgets

- worker: a p6 test that asserted enforce mode only records was replaced, because enforcement now exists
- review: left for the final review: events still in the pipe after a rule stop are not read, so a forbidden call right behind it can be typed no_progress; a crashed open turn can be charged from a snapshot up to 30 seconds old; cancelled can overwrite rejected_capability in a small window
- scope: out-of-plan test-only fix at the owner request: an ordering race in the fake command of the supervision swap test; verified with that test file only, the next phase merge runs the full suite

## p9-phase-brief

- review: left for the final review: retry feedback of a final-review repair is not cut to fit the prompt limit, so that path can stop with Blocked after an attempt is recorded (it fails closed); the unknown-dependency refusal is tested only at unit level

## p10-compaction-recovery

- worker: salvage also refuses a changed shared ref (a completed turn only records it) and requires a verified model identity, which section 3.7 does not say; a seeded attempt is never salvaged again; an untracked file outside the edit scope is listed, not refused
- review: left: a parent directory swapped for a link between check and write in Workspace.seed (same-user, detective limit); a failed compaction names no model in the export, so its model is not checked (unchanged from p4)

## p11-report

- worker: the plan names no metrics for proposed limits, so the report proposes the three phase budgets and inspect_compactions at 1.5 times the maximum of one delivered turn; --state takes a run directory or its parent
- review: non-blocking findings left: no global work or byte cap, some skipped entries are not counted, a --state link with a trailing slash is followed, no test covers the caps
- review: native-report never proposes inspect_compactions below 1, because the configuration needs a positive integer

## p12-eval-phase

- review: left for the final review: publish() does not check phase_eval itself and relies on the caller guard and the state name; after a resume a failed second attempt records the attempt-limit message instead of the real failure

## p13-retire

- worker: the changelog also has a Fixed entry, for the out-of-plan board upload fix; the run guide is now longer than the 400 lines the docs index check warns at; the guide states that the seed build does not check wheel hashes, so the digest pin shows the seed is unchanged, not authentic

## Final review

- final: blocking: successful compactions are never counted, so inspect_compactions cannot fire and the report can propose 0 (plan 3.6); fixed in fix-4
- final: blocking: the assess and inspect checkpoints do not tell the operator while the turn runs (plan 3.6); fixed in fix-4
- final: second review, blocking: counting compactions at turn end judges every time and budget rule again with a later clock, so a finished turn can be recorded as over a limit; awaiting the owner
- final: the owner chose to fix the second review finding and run a third review; fixed in fix-5
- final: third review, blocking: no test checks the turn-end wording of the checkpoint line; the fix itself was confirmed; the owner chose to add the assertion in the fix round, with no fourth review

## Finishing

- scope: out of plan, on the owner's request: three flaky tests fixed on this branch, one with a product change in the board server (the report upload slot is freed before the reply)
- review: fix round changes beyond the plan design: the capability stop is an allowlist of implementer tools, record mode budget figures stay per turn (documented), the ledger is pre-read bounded and without following links before the lock, pip and setuptools are pinned in the seed build
- final: fix round: 34 fixed, 5 declined

## Owner review correction round (fix-7)

- review: the owner's independent review of e008305 asked for this round beyond the plan design: native runs need an administrator-provisioned `runner` and refuse to start without one (plan 150 runs verification as a plain child process)
- review: role and review turns work in a `.snapshots` directory under worktree_root instead of the controller's temporary directory, and their exports are checked for capability violations too
- worker: the runner is refused only inside the checkout, the state or worktree_root; its ownership and isolation are not checked and are a deployment acceptance item
- worker: the server password reaches every OpenCode client, role turns included, and nothing else
- worker: the seed build takes an optional trusted hash manifest; prepare-env does not repeat the hash check, and the npm cache and organization base are not hash-checked
- review: left: a review snapshot is used by path after it is built by descriptor, and the controller's Git commands read the shared config; both are documented residual risks
- worker: the kernel isolation test is skipped where unprivileged namespaces are unavailable

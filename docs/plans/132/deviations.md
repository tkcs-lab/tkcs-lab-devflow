# Deviations: plan-contract-v2

Written by the implement orchestrator after each phase merge; workers never edit this file.
Every deviation from the plan is listed under its phase. "None." means the phase followed the plan.

## p1-manifest-v2

- worker: literal_path also rejects non-printable characters and a verify cwd must be "." or a literal path without dollar, backtick or tilde; stricter than the plan text, added after the security review
- review: diff inside touches; no protected path touched; scope check ok
- final: the message "phase '<id>': verify must be a list of mappings" in _check_v2_phase is not in the plan's 3.1 message list

## p2-scopes-and-trust

- worker: read_first_paths strips only trailing dot/semicolon and wrapping quotes, so dotted paths such as .tld/x stay intact; the check_commands dedupe never lets a verify_after_merge string hide a phase entry that has a cwd; verify_key counts a present cwd key; tracked_paths passes --end-of-options (hardening after security review); one extra test added
- worker: the worker also added a CHANGELOG line under Unreleased (outside touches, changelog is always ignored by the scope check); the security role was not rerun after the hardening commit (non-blocking findings only); derive_scopes does not re-check literal_path and relies on validate
- review: diff reviewed: inside touches plus changelog, no protected path; fast checks green after merge

## p3-approval-v2

- worker: --plan-path without --approve-plan is refused; version 2 records carry no role_reports; a plan commit without a file at the plan path fails with its own message; scope errors are scrubbed before printing and multi-line verification commands are refused at approval (security review fixes); the worker did not run every dod row (template profile, admin policy, fixture manifests)
- review: diff inside touches; no protected path; full suite green after merge; .openspec.yaml in the bundle must be handled by p4 and p5
- final: extra test test_plan_contract_approval_spec_variant_roundtrip (commit 45d263d) added beyond the briefed tests

## p4-controller-scopes-verify

- worker: the unsafe-verify-command test patches safe_text because control characters never pass approval; the second no-scope-file case is its own parametrized test; verify_commands also blocks an expect_exit that is not an integer from 0 to 125; in implement.py the ledger-exists check runs before the local-branch check and the local-branch probe is bounded (only git exit 1 means absent); the final -k plan_contract_controller run was not repeated after the last commit
- review: diff inside touches; no protected path; full suite and plan-contract tests green after merge; open: a command confirmed at the controller gate never enters verify_allowed and verify_key is not injective (phases.py, outside this phase)
- worker: fix-1: none reported; the worker rewrote the security reviewer's shorter report line into the at=... verdict=... form before roles verify; only the test suite of the dod rows was run
- review: fix-1 merged: verify_allowed is now trusted plus every unknown command (all unknown commands are confirmed by the record or the gate, which raises HumanRequired when declined); a test covers confirmed and declined; fast checks 9081 passed, -k plan_contract 174 passed
- worker: fix-2 (non-blocking round): 13 findings fixed in own commits, 3 declined (protected paths or no fix needed); the worker reported three new notes (default profile lookup in tld plan scopes uses the current directory, manifest.tracked_paths runs plain git, --profile of tld plan scopes is undocumented in cli.md); none acted on

## p5-start-from-plan-commit

- worker: the push reconciliation in implement.py also catches the quick transport Blocked class; the ancestor check runs through git_argv and output with GIT_NO_REPLACE_OBJECTS=1 (security review fix); the earlier plan-file controller tests now use a FakeGitHub subclass that starts at the plan commit
- review: diff inside touches; no protected path; full suite and plan-contract tests green after merge; open: history between base and plan commit is not checked, only the net tree; a push timeout message may be wrong if the server applies the update later
- final: extra test test_plan_contract_controller_openspec_marker_in_bundle (commit 40a73b7) added beyond the briefed tests

## p6-claude-route

- worker: none reported; the worker matched the implement.md step 3 anchor without the leading backtick (same single occurrence) and rewrote the reviewer verdict word to the role-card format; the baseline refresh also updated the quick.md hash
- review: diff inside touches; no protected path; fast checks and eval baseline green after merge

## p7-retire

- worker: none reported in the doorbell; the worker's security rounds fixed a dropped spec sentence, a case-sensitive test and doc inaccuracies (the challenge digest is the candidate SHA-256); the last security review hit the usage limit mid-run and was not re-run after the final doc commit
- review: diff inside touches, no code changed; spec validate 14 passed; after merge the fast checks showed two unrelated flakes (test_board_server connection cap under load, test_board_report slots) that passed on re-run; -k plan_contract 172 passed

## Final review

- final: blocking 1 (p4): a verify command confirmed at the post-integration gate was still refused; sent to fix worker fix-1
- final: blocking 2-4 (p3, p5, p1): three missing deviation entries, recorded by the orchestrator under p3, p5 and p1
- final: open items of the p4 and p5 reviews (confirmed-at-gate verify commands: fixed by fix-1; verify_key not injective, the anchor ancestry check on the net tree only, the push-timeout wording): the latter three are non-blocking, left unchanged and listed in the pull request

## Finishing

- final: scope disposition: every phase's scope check was ok with no out-of-scope path, so nothing is accepted or reverted
- final: fix round: 13 fixed, 3 declined

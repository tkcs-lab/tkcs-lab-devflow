# Deviations: native-opencode-execution

Written by the implement orchestrator after each phase merge; workers never edit this file.
Every deviation from the plan is listed under its phase. "None." means the phase followed the plan.

## p1-native-config

- retry: sent back once: the security review had run at the wrong point (adhoc) and roles verify failed; the worker reran it at implement_phase and added no commit
- worker: hardened the config and journal checks beyond the brief after its security review (regular-file, size and owner checks, typed journal fields); no design change
- review: none

## p2-worktree

- worker: hardened the shared-state snapshot and the proposal beyond the brief after two blocking security findings: also digests commondir and gitdir of the worktree, requires the provisioned real directory with unchanged git dirs, ignores submodules in both status calls, reads never follow links, run directory owner and mode checked, 4 extra tests
- review: full suite was not re-run by the worker after its last two hardening commits; the orchestrator ran it on the merged branch (green)

## p3-stall

- worker: none
- review: none

## p4-implementer-agent

- worker: none
- review: the reviewer noted that the deny patterns may not match a bare git subcommand and that evaluation order is unverified; both are settled by probe pack B and accepted at gate line 7, no code change

## p5-opencode-driver

- worker: the session id must match ses_ followed by letters and digits and deeply nested JSON counts as malformed or unconfirmed (added after the security review); confirm uses a plain subprocess run as the brief states
- review: the worker re-ran only its own test file after its last commit; the orchestrator ran the full suite on the merged branch (green)

## p6-native-controller

- worker: Fixed beyond the brief: refs.txt is written with O_NOFOLLOW and mode 0600 in a 0700 evidence directory. Open points for later phases/guide: the real session title carries a sequence suffix that Result does not expose (find orphans by the tld-<run>-<label>- prefix, or add a title to Result in p7); native verification limits only seconds and log_bytes, so a setsid descendant can outlive a timeout (add to the accepted risks); a completed process with malformed output gives session_invalid, which th
- worker: (continued) The plan leaves open that a completed process with malformed output gives session_invalid.

## p7-resume-evidence

- worker: The resume deviation entry uses tag retry (text "Resume: ...") because resume is not an allowed tag in deviations.py. Journal resume events carry the inventory one line per worktree (class in phase) since the journal schema has no inventory key. execute refuses a second non-resume start of a native run before its try block. Hardening from the security review beyond the brief: unconfirmed human[] rows refuse resume; the remaining-findings check runs in the pure refusal step; no-gate integration a
- worker: (continued) No-gate integration adoption requires parents == [head, result]; orphan matching also requires the same attempt. Not done by the worker: tests for those hardenings (tampered integration commit with same paths, unconfirmed human row, orphan attempt mismatch) and a re-run of the security review after them.
- worker: Also open: the ledger title is tld-<approval id>-<label> while NativeController names real sessions tld-<run>-<task>-<seq>; no CHANGELOG entry, resume is not reachable from the CLI until p8.

## p8-entry-preflight

- worker: Ctrl-C tests send a real SIGINT to the main thread once the fake opencode has started its turn, because confirm is never called while a turn runs. Five extra tests beyond the brief (redirects not followed, refused approval runs nothing, resume refuses another approval ledger, bounded OpenCode version string, resume with a different scope file) and a scopes-differ-on-resume check. The roles preflight builds a throwaway Implementation with the approved record, derived scopes and profile. Open: a n
- worker: (continued) Open: a non-HTTP listener on the server port raises an uncaught http.client.HTTPException in the preflight (still refuses, with a traceback instead of a Blocked message); the scopes-differ-on-resume check has no test; no CHANGELOG line (not in the phase edit list; p9 adds it).

## p9-docs-retire

- worker: Before archiving, the delta specs were edited to match the build (verification limits only seconds and output bytes; session title starts with tld-<run id>-<label>); requirements over 500 characters fail spec validate, so those points sit in scenarios. The guide gained two residual-risk items beyond the brief (keep secrets out of commands; the publication credential is readable by every turn, owner chooses handling at gate line 7). Security review ran three times; the last fix commit (four non-b
- worker: (continued) The last fix commit (four non-blocking doc fixes) was not reviewed again. Plan text lines 276 and 311 still carry the looser rm -rf guards of pack A step 10 and cleanup; the guide has the stricter ones (the plan directory belongs to the orchestrator and was not edited).

## Final review

- final: Review 1 (changes, 8 blocking). 1: SECURITY.md local OpenCode workers section still promises controller-only credentials and ledger under the native runtime (p9) - fix-3.
- final: 2: no negative tests for the adoption parent checks in _adoptable (p7) - fix-1.
- final: 3: refusals for an unconfirmed human[] row and for two final[] entries with findings are untested (p7) - fix-1.
- final: 4: the scopes-differ-on-resume check is never reached by its test (p8) - fix-2.
- final: 5: after execute(resume=True) the native path goes on to publish(); plan 3.10, the guide and the spec say a resume stops at verified (p8) - fix-2.
- final: 6: R15(a) loopback look-alike, userinfo and [::1] cases missing in test_native_config (p1) - fix-3.
- final: 7: the spec scenario "Verification limits are seconds and output only" has no test or acceptance item (p9) - fix-3.
- final: 8: deviation text was cut at 500 characters for p6 to p9 (orchestrator) - fixed by the orchestrator: the text was re-added as further entries.
- final: Fix round: fix-1 (p7 tests), fix-2 (p8 resume stops at verified; scopes test) and fix-3 (p1 loopback cases, SECURITY.md native paragraph, verification-limits scenario moved to the guide risks) were merged. Full suite after merges: 9496 and 9503 passed. One full-suite run after the fix-2 merge showed 1 failure (test name not captured) and passed on rerun; one worker run showed 2 failures and passed on rerun: suspected flake, unresolved.
- final: Review 2 (changes, 1 blocking). All 8 blocking findings of review 1 confirmed fixed. 1: the main() branch for a resumed native run returning None (prints "Run verified. Publish with --resume-publication.", exit 0) has no test (adapters/opencode/implement.py:342, fix-2 / p8). Waiting for the owner (ask a-49e3bd8be2fa7f3e).
- final: Owner answered fix for review 2. fix-4 (test for the resumed native main() exit) merged; full suite 9504 passed. The earlier suspected flake is identified: tests/core/test_guard_mutations.py::test_only_public_and_pubkey_exempt_a_name[REPUBLISH_API_KEY] builds random content with _rand(40) and failed once in a worker run (passes alone); neither that test nor src/tld/guard is touched by this branch, so it is a pre-existing random flake, left for the owner.
- final: Review 3 (approve): the review 2 finding is fixed (mutation check failed as expected); all final_checks pass; full suite 9504 passed. Non-blocking findings of reviews 1 and 2 go to the fix round.

## Finishing

- final: Scope drift disposition: no drift; every phase scope check was ok and no out-of-scope paths were recorded.
- final: dod on the feature branch: profile and policy validations, privacyfence manifests, spec validate (15 passed), sysml check and render, docs-index (0 errors, 2 pre-existing warnings) and the full suite (9504 passed) all passed. Roles at dod: reflektor and tech-writer, 0 blocking, 11 non-blocking; both feed the fix round.
- final: fix round: 22 fixed, 5 declined. fix-5 merged (Fixes-Finding trailers F1-F6, F8-F20, F23-F25); full suite 9513 passed, dod steps 1-4 passed, security-reviewer at implement_phase blocking=0. Declined: F7 and F27 (the plan directory is the orchestrator's), F21 and F22 (design changes, documented in SECURITY.md and the guide), F26 (no code change asked).
- final: The first full-suite run after the fix-5 merge hung after two failures at about 5 percent; the container had restarted meanwhile. Two reruns from a clean stdin completed, one green (9513 passed, 16 skipped); the fix-5 test files alone passed (349).
- final: Open points left to the owner: the publication-credential choice at gate line 7. The deployment host name and user were replaced by placeholders in the plan, the evidence summary and the guide at the owner's request (the captured evidence files are unchanged).
- final: Owner correction round after the PR opened (fix-6, merged): C1 a native turn is accepted only when the stream ends with step_finish reason stop and the export reads succeeded (new outcome incomplete; no error event was captured, so none is decoded); C2 output_limit, incomplete, missing or invalid session and failed turns are possibly active orphans and a resume stops at the gate orphan session recovery.
- final: fix-6 continued: C3 shared-state digest hashes contents (bounded, no symlink following; a hooks directory that is itself a link is recorded, not compared behind the link); C4 gate line 7 requires a saved credential decision and the guide describes publishing with --resume-publication from a second shell; C5 host and user placeholders in the guide. The plan files were sanitized by the orchestrator. Full suite 9538 passed, 16 skipped.
- final: fix-6 limits left open (reported by the worker, not fixed): in-run retries after a killed turn are not gated; role and review turns are not listed as orphans; no journal record before the process starts; orphan dedupe by label and attempt can merge two review turns; hook file mode is not in the digest; U+2028 in model text can split a line and give a false session_invalid. Whether the OpenCode 2.6.4 server keeps running a turn after its client is killed is not established.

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

- worker: The 32 MiB record total is a module constant, because the Caps signature of the plan has no field for it
- worker: Files the owner cannot read are opened by adding owner read on the pinned inode and restoring the mode
- worker: The holder sends F, not N, when the export breaks after data frames went out; an unchanged exit marker is rewritten
- review: apply can leave the exit marker behind when restoring a directory mode fails after the marker is written; the client removes the marker on any apply failure

## p3-engine

- worker: Added container_pid, two flags on Job for the launcher, keyword arguments on Engine for tests, and a preflight read of the slice through systemctl; the command container is created in start_command
- worker: The worker had no virtual environment and saw one wheel build test error; the post-merge checks passed in full
- review: Left open: the empty Docker configuration directory sits in the shared temp directory (the service needs PrivateTmp or an own directory); kill racing close can report a false cleanup failure; start_command does not require check_unit, so the launcher must call it first

## p4-launcher

- worker: Launcher and main take test-only keyword arguments; no command-line option uses them
- worker: Bounds beyond plan 3.6 after security review: the last F and C frames give up after the header timeout, the header deadline starts after authentication, an inherited socket needs LISTEN_PID, a --socket file is at most mode 0660
- review: Left open: the X frames relay the docker CLI error output of start -a with the container stderr, so daemon messages can reach the authenticated caller
- review: Merge verified together with p5-client in one run; full suite with 4 parallel workers and test_guard_mutations.py serial, approved by the owner in chat

## p5-client

- worker: The worker did not finish the full suite; the post-merge checks cover it
- worker: The client forwards the whole environment and the launcher refuses other names; it packs input before connecting; a half-way refused export is read up to C; .tld-no-marker is reserved inside .venv
- review: Left open: a launcher F can be lost when the client send hits a broken pipe; the status is still 197
- review: The first commit of the phase has no Plan-Phase line; the merge commit carries the trailer

## p6-docker-tests

- worker: Local runs could not exercise cgroup v2, systemd or the slice; 22 of 23 Docker tests passed with three host patches, so the CI job verify-runner is the only proof of that path
- worker: The CI job has one extra step: systemd cgroup driver and kernel.core_pattern=core on the throwaway runner; it inherits the top-level read-only permissions instead of a job-level block, as test_ci_workflows.py requires
- review: Left open from the security review: image environment values are checked only in the command environment, and the never-sent canary of the worktree call is checked only on the caller side
- review: The pinned image digests of the test Dockerfile were pulled once and not checked separately against the official repositories
- review: Some commits of the CI fix have no Plan-Phase line or keep it in a separate paragraph; the merge commit carries the trailer
- final: CI showed every job refused on a real cgroup v2 host: the holder was not running yet at the unit check. check_unit now waits up to 10 seconds for it and stays fail-closed
- final: The launcher writes a second log line for a refused unit check (launcher: unit check refused: fixed reason), where plan 3.6 says one line per job

## p6b-docker-limits

- worker: The suite workflow calls verify_seed.main through a small driver that records output, runs on a clone whose pytest commands have -rs added, and starts the launcher through the test-only wrapper with the peer check replaced
- worker: The suite workflow could not run before the pull request; a local rehearsal passed 10505 tests with 200 skipped, which the expected-skips list is derived from; the anonymous base-profile fetch of the seed build is untested in CI
- review: Left open from the security review: one test does not assert the exact refusal text
- final: Scope was extended to three older test files: test_verify_runner_client.py (socket directory under /tmp), test_verify_runner_deploy.py (the systemd-analyze filter now keeps only lines naming our units, with a case proving a bad directive is reported) and test_verify_runner_launcher.py (a test-side race fixed); no production code changed
- scope: out of scope, accepted: tests/core/test_verify_runner_client.py
- scope: out of scope, accepted: tests/core/test_verify_runner_deploy.py
- scope: out of scope, accepted: tests/core/test_verify_runner_launcher.py

## p7-deploy

- review: Left open for the final fix round: package_dir in launcher.example.json is the client path, but the installer puts the host package under /usr/local/lib, and preflight does not probe package_dir
- review: Left open from the security review: uninstall runs reconcile as root, ignores an enabled but stopped socket, an upgrade keeps old .py files, an existing tld-verify account is not checked, the service unit could be sandboxed further
- review: test_cancel_while_the_job_starts failed three cases once under parallel load in the worker run and passed alone
- final: fix-2 set package_dir in the example to the installed path; it also changed the expected mount source in test_verify_runner_engine.py and the example in tests/verify_runner_support.py, added a deploy test, and added a guide note that an existing launcher.json keeps the old value
- review: The fix-2 worker ran its security review outside the implement_phase point, so the orchestrator ran it again (pass); the Plan-Phase line of the worker commit is outside the git trailer block; the merge commit carries the trailer
- final: test_tag_step_tags_the_digest_with_the_version_and_latest failed again in the parallel run after fix-2 and passed alone

## p8-acceptance

- review: Left open from the security review: no test for the UNKNOWN network probe or for the cancel wait, no note when leftover processes cannot be observed from the controller container; the last two commits were not reviewed again and go to the final review
- worker: The script also refuses canary paths it cannot test and out-of-range timing and limit options; the leftover check inside the controller cannot see verifier processes, so ma2 keeps the docker listing check

## p9-pytest-scratch

- worker: The worker ran the full suite with the system python, where two wheel build tests errored; the post-merge checks cover it
- review: Merge pushed before the post-merge checks finished, at the request of the unpushed-commits hook

## p10-retire

- review: The phase commits have no Plan-Phase line; the merge commit carries the trailer
- final: test_tag_step_tags_the_digest_with_the_version_and_latest failed once in the parallel post-merge run and passed alone; the change does not touch it

## Final review

- final: the shipped launcher.example.json names the client path as package_dir; a fix worker corrects it
- final: the CI fix of the unit check and its extra launcher log line were missing from this file; added
- final: the p6b edits of three test files outside its touches were missing from this file; added

## Finishing

- scope: p6b-docker-limits changed three test files outside its touches; accepted, merged as is
- review: The Fixes-Finding lines of the fix round commits are outside the git trailer block
- review: The fix worker did not repeat its security review after fixing its blocking finding, so the orchestrator ran it on the fix round diff: no blocking finding, 8 non-blocking ones listed in the pull request and not fixed
- final: fix round: 29 fixed, 7 declined
- final: First suite run on the pull request: both full runs through the runner passed, but tld ops spec validate failed because the CI stand-in image had node without npm; npm is now copied into that image and the guide lists it
- final: The suite workflow stopped at a failed check before reporting its figures; the shell now records the status and goes on to the report
- final: A pre-existing race in test_connections_beyond_the_cap_get_503 failed test (3.11); the test now judges the retried request itself
- final: The second suite run on the pull request passed both suite runs; expected-skips.txt listed one systemd-analyze skip where there are two, the second test having been added by p6b after the list was made; the count is corrected
- final: A passing suite run reported an impossible scratch peak: the sampler counted the host filesystem when it looked at a volume before its tmpfs was mounted; it now counts tmpfs only

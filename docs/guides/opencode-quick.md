# Attended OpenCode quick on Linux

Use the [read-only launcher](opencode.md) for inspection or the [attended planning controller](opencode.md#attended-full-planning) for full-plan approval. Quick uses the same pinned OpenCode
1.19.6 binary and single loopback Bifrost model. It also needs Python 3.11+ with PyYAML, Git, ripgrep, the
GitHub CLI, a trusted checkout of the target repository and an administrator-provisioned sandbox runner.
The target checkout must already contain the remote default commit and its pinned profile base cache.
Resolve and validate the profile from that checkout before launching quick.

## OS and GitHub setup

Run the controller as a trusted operator on an isolated development machine. Keep the reviewed toolkit,
provider and sandbox configuration, source Git metadata, status directory and scoped GitHub credentials
outside worker control. GitHub must report the profile's agent account with Write access and no Maintain,
Admin or ruleset bypass. Keep default-branch and tag rules, required reviews and CI checks in force.
This identity is for the controller. The OpenCode worker and verification commands receive no GitHub credentials.

Use a separate OS user, container or VM with an enforced filesystem, process and network policy. A Git
worktree does not supply isolation. Give the worker an empty home and the disposable project tree. Mount
the toolkit, binary, runtime configuration and all executable dependencies read-only. Keep host and operator
homes, policy and state directories, Git metadata, credentials, SSH agents, the Docker socket and other host
service sockets out of the sandbox. Never expose a prod or LAN service. Terminate the entire process group
or container on exit, interruption or timeout.

The controller invokes the administrator's runner with these positional arguments. Use absolute paths visible
at the same locations on both sides. A dash means that the capability is absent.

```text
RUNNER MODE PROJECT RUNTIME_HOME GUARD_SOCKET RELAY_PORT -- EXECUTABLE ARG...
```

| Mode | Filesystem and process requirements | Network and socket requirements |
| --- | --- | --- |
| `build` | Run the pinned OpenCode TUI with the operator's terminal. Only the disposable project and runtime data can be writable. See the architecture for shell-route limits. | Route worker loopback at the supplied port to the controller's one local inference relay. Expose the supplied Unix socket only to this runtime. |
| `review` | Run the pinned OpenCode process with a read-only project and fresh runtime data. | Route only the supplied relay port. The guard socket is absent. |
| `verify` | Run the pinned-profile command in a disposable copy, with the project as its working directory. Provide reviewed, preinstalled dependencies. | Deny network and host sockets. The relay and guard socket are absent. |

The runner must preserve argv and the controller's sanitized environment. Start with a closed network and
forward only the per-run relay endpoint. The build sandbox must prevent execution of repository code and
prevent access to the guard socket by other processes, including code executed in the verification sandbox.
The controller trusts this administrator-supplied runner and cannot attest its enforcement. An ordinary
passthrough wrapper does not meet the contract. Bifrost must route to the configured local model and must
have upstream fallback disabled. The provider relay inherits the Session 01 redirect and endpoint limits.

## Start a quick run

Choose a single coherent S or M task, with mechanical acceptance criteria and at most eight explicit text
paths. The implementation and optional fix round together can change at most 300 added or removed lines.
Use Plan for broader scope, new dependencies, protected paths, tasks involving manual steps, and work
that changes behavior or architecture under a spec or SysML profile. Quick requires the default
`<type>/<kebab-case>` branch pattern and an allowed `feature` prefix.

```sh
python3 adapters/opencode/quick.py \
  --project /path/to/trusted-checkout \
  --state-dir /private/path/quick-runs \
  --sandbox /admin/bin/tld-sandbox \
  --model-config /private/path/model.json \
  --opencode /path/to/opencode \
  --size S --path src/greeting.txt --path tests/greeting.txt \
  --title 'Correct the greeting' \
  --request 'Correct the spelling of the greeting and update the matching fixture.'
```

Use `--issue NUMBER` for an existing open issue in the same repository. Quick checks its author and can take
the body as the scope description when `--request` is omitted. Review the exact question, including paths and
branch, before selecting **Authorize**. A new tracking issue is created after that selection. Build requests
**Finish** after editing. After confirming, exit the OpenCode TUI to start verification and fresh reviews.

Quick blocks on applicable manual or conditional DoD items, an active central board configuration, a steward
policy, required edit-mode roles, Reflektor or dependency audits. Those require a runtime that can complete
their checks. Disappearing approvals, interrupted sessions, unverified edits, missing or blocked reviews and
red verification stop before publication. One fix round is available for review findings. Quick can read CI
for up to `--ci-wait` seconds and records the observed check runs and statuses for the exact PR head.
Pending, absent or failed checks remain visible. GitHub determines whether required checks and human reviews
are satisfied.

The printed status file records the run, issue, branch, pinned base, verification commands, commit, PR and CI
as they become available. An interrupted or failed run never auto-resumes. The disposable checkout is removed
when the controller exits. Check the recorded stage and reconcile the issue, branch or PR before starting
again, particularly after an interruption during issue creation or publication.

## Disposable-repository smoke checklist

1. Run the pinned adapter tests with the versioned binary and a fake loopback gateway. The tests use temporary
   repositories and fake workflow services.
   ```sh
   OPENCODE_TEST_BINARY=/absolute/path/to/opencode .venv/bin/python -m pytest tests/adapters/opencode -q -rs
   ```
2. On the intended sandbox host, test the runner in each mode using harmless temporary canaries. Verify that
   an edit or verifier cannot read the controller's fake credential file, write trusted configuration or
   status, use the Docker socket, reach another loopback port or reach external networks. Verify that verification
   cannot reach the guard socket and that exit kills descendants. Use loopback fixtures, never live credentials.
3. In a disposable repository with a `trunk` default, a supported profile and one text file, authorize a
   small edit, complete Finish and observe fast checks, fresh review, DoD, then one feature commit and one PR.
   Compare the resulting commit with the approved paths and base. Use the fake services in the tests.
4. Repeat with a protected path, credential-shaped fixture, out-of-scope edit, missing reviewer, failing
   check, large task and a cancelled or interrupted question. Confirm the status trail and absence of a
   published change. Check that the neutral guards reject merge, approve, force push, tag and writes to
   the actual default branch even when an edited working profile says otherwise.
5. The OpenCode event tests exercise native questions and pre-tool refusal against fake inference. They
   provide no evidence about the host OS policy or the live GitHub repository's rules or CI. Verify these
   controls separately before any operational use.

[OpenCode guard architecture and next-session handover](../architecture/opencode.md)

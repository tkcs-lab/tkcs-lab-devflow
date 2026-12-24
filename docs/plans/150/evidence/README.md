# mb1: probes of OpenCode 2.6.4 (plan 150, section 3.10)

Run by the owner with `mb1-probe.sh`, inside the deployment container as `coder`, model alias `bifrost/local-coder`. Data only. `summary.txt` is the script's own summary; the other files are its raw outputs (empty files left out, host, probe path and provider settings replaced).

The script used its **own `opencode serve`** with a private `HOME` and a copy of the configuration. In that copy `compaction.keep.tokens` was 2000 (deployment: 15000), `compaction.buffer` was removed (deployment: `20%`) and three test models were added. The deployment server was probed only for `p2term` below.

## 1. Server environment

Ran a shell script through the shell tool, with `MARKER`, `HOME` and `TMPDIR` set differently on server and client (`p1env-*`).

- The shell saw the **server's** `MARKER`, `HOME` and `TMPDIR`. The client's environment did **not** reach it.
- `pwd` and `git rev-parse --show-toplevel` were the client's worktree.
- `pip config list` in the worktree's venv showed the `pip.conf` settings.

## 2. Terminal state

| Turn | How ended | Client exit | `info.outcome` | Last message | `time.idle` |
|---|---|---|---|---|---|
| `p2ok` | finished | 0 | `succeeded` | `idle` | set |
| `p2cancelgen` | SIGINT during generation | 124 | `interrupted` | `idle` | set |
| `p2cancelshell` | SIGINT during `sleep 240` | 124 | `interrupted` | `idle` | set |
| `p2term` | SIGTERM, then SIGKILL after 0.5 s (as tld does), during generation | 124 | `interrupted` | `idle` | set |
| `p2killed` | SIGKILL on the client | 137 | none | `user` | none |
| `p2failed` | model that does not exist | 1 | `failed` | `idle` | set |

- After SIGKILL the export did not change over three samples 30 s apart and never showed a terminal marker. The export cannot show whether the server kept generating.
- After the cancelled shell call, no process with a command line starting `sleep 240` was found.
- `p2term` was run separately against the **deployment** server after the script (`p2term-output.txt`, the owner's pasted output of a grep over the export). It ends a client the way tld's controller does (`src/tld/workers/process.py`). The shell-call case was not repeated with SIGTERM.

## 3. Compaction

A small-context session model reading a file in ranges (`p3ok-*`, `p3fail-*`); for the failure, a compaction model with an output limit of 80.

- Exports hold messages of type `compaction` with `status` `completed` or `failed`, and `reason` `auto`.
- A failed compaction emits an `error` event `compaction.failed`, "Compaction summary reached the output token limit", the client exits 1 and the outcome is `failed`.
- Every later turn of that session (`-s`) failed the same way.

## 4. Large read

One `read` of a 3900-line file with no offset or limit (`p4read-*`).

- The output was 56004 characters, ending `[Output truncated. Continue reading with offset: 967]`.
- The configured `tool_output` (`max_lines` 500, `max_bytes` 16384) did not shorten it. No server setting that shortens a `read` was found.

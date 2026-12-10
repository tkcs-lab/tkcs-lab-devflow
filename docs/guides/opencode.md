# Install the read-only OpenCode launcher on Linux

Keep a reviewed checkout of this toolkit available. The installer uses Python 3.11+ and takes an existing
OpenCode **1.19.6** executable. Acquire that exact version from the [upstream release](https://github.com/anomalyco/opencode/releases/tag/v1.19.6)
or a versioned OpenCode npm package. The Linux x86_64 check used the direct `bin/opencode` from
`opencode-linux-x64@1.19.6`. Pass the binary with `--opencode` when it is outside `PATH`. The installer
checks the binary version in a temporary home. It makes no downloads and requires no credentials or root access.
Checking or launching also requires Git on the system path, `rg` (ripgrep) on the operator's `PATH`, and
`/bin/false` to disable the native interactive shell. The launcher supplies the installed ripgrep to OpenCode.

From the toolkit checkout, preview and install into a dedicated user config root:

```sh
python3 adapters/opencode/install.py install --dry-run
python3 adapters/opencode/install.py install
```

The default location is `${XDG_CONFIG_HOME:-$HOME/.config}/tld-opencode`. Pass `--config-root /path/to/config`
and `--opencode /path/to/opencode` before each subcommand when using custom locations. The installer
creates `tld-opencode-1.19.6.json` atomically and reports unchanged contents on a repeat run. It preserves all
existing user settings and older versioned contracts, which can be kept for rollback with their corresponding
toolkit checkout and binary. If a file at the managed path already has different contents, it stays in place
as a backup and the installer reports the collision. Use a fresh config root to continue. The launcher merges
its managed contract with a separately owned model file in memory. In-place merges into an existing OpenCode
JSON or JSONC file are unnecessary. This setup also leaves the project's `.opencode/` and `opencode.json[c]`
untouched. Hosts with `/etc/opencode/opencode.json[c]` require an administrator to arrange a separate environment
for the verified launch path.

## Local-only model routing

Copy [`bifrost.example.json`](../../adapters/opencode/bifrost.example.json) to `model.json` in the selected config
root if that file is absent. Replace the three `REPLACE_WITH_LOCAL_MODEL` occurrences with the operator's
local, tool-capable Ollama model identifier. Adjust the loopback port to match the local Bifrost gateway.
The model file declares one provider and selects the same model for primary and auxiliary requests. The launcher
only accepts a literal loopback URL, an explicit port and the `/openai` path, with no credential fields or
fallback providers. Its chat relay refuses HTTP redirects. Configure the local Bifrost gateway to route Ollama locally and disable any gateway-side
fallback or routing to a remote upstream. The launcher does not configure or attest the gateway itself. [Bifrost's OpenCode configuration](https://github.com/maximhq/bifrost/blob/main/docs/cli-agents/opencode.mdx) · [Ollama provider](https://github.com/maximhq/bifrost/blob/main/docs/providers/supported-providers/ollama.mdx)

```sh
python3 adapters/opencode/install.py check --model-config adapters/opencode/bifrost.example.json
python3 adapters/opencode/install.py check --model-config adapters/opencode/bifrost.example.json --agent plan
python3 adapters/opencode/install.py check --model-config adapters/opencode/bifrost.example.json --agent build
python3 adapters/opencode/install.py launch --project /path/to/repository
```

`check` prints the parsed config or effective native agent permissions and makes no inference requests. It
accepts the sample placeholders for validation. `launch` requires a concrete model in `model.json` or the
file specified by `--model-config`. Both commands take a Git checkout with at least one commit. The runtime
sees a temporary snapshot of Git `HEAD` as exported by `git archive`. Uncommitted files, symlinks, `.env`
files, and Git metadata are excluded. The session starts in Plan, with the snapshot and session history in
temporary storage. See the [architecture and compatibility matrix](../architecture/opencode.md) for the Plan
and Build boundaries.

## Verification

The Linux x86_64 `opencode-linux-x64@1.19.6` npm artifact was checked against its registry SHA-512
`SUQS023u46+2+wMUej1Cm8VSFpHUd2c6cO4m2r7suRaCgrdIjR1iXr7ebl31xb/gHzaYS65xnj1fxRqHpzhU1A==`.
The extracted `bin/opencode --version` reported `1.19.6` in an isolated home. The pinned integration tests
run `debug config`, `debug agent` for Plan and Build, and a headless check against a fake loopback gateway.
No live Bifrost or upstream model is required for these checks. Other Linux architectures and OpenCode releases
have no runtime verification in Session 01.

```sh
OPENCODE_TEST_BINARY=/absolute/path/to/opencode .venv/bin/python -m pytest tests/adapters/opencode -q -rs
```

Set up the test environment as described in [Contributing](../../CONTRIBUTING.md#setup).
The installer and matrix tests also run with a fake executable. The integration tests are reported as skipped
when `OPENCODE_TEST_BINARY` is absent and fail if it names an incompatible binary.

For attended implementation, use the separate [local quick controller](opencode-quick.md).

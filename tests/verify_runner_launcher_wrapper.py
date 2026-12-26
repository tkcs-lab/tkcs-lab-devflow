"""Test-only entry point of the real launcher (plan 153, phase p6b): `bin/tld-verify-launcher` has no option that turns
authentication off or lets a configuration file be owned by a user other than root, and a test asserts that. This
wrapper calls the very same `launcher.main` with the two things injected that a test needs:

- the configuration is loaded with `require_root=False` (the test user owns the file);
- the authenticator accepts every peer, when `VERIFY_RUNNER_WRAPPER_AUTH=none` (required: `none` or `real`; `real` keeps the real `authenticate`); it refuses to run as root.

`VERIFY_RUNNER_WRAPPER_CALL_TIMEOUT=<seconds>` shortens the timeout of every Docker call (the engine's is 30 s), so a
held request of a test is given up quickly. Everything else (the lock, the socket on descriptor 3, the reconcile at
start, the serve loop) is the launcher's own code. The wrapper is started with `LISTEN_FDS=1` and sets `LISTEN_PID` to
its own process id, which the launcher requires and which cannot be known before the process exists.
"""
from __future__ import annotations

import os
import subprocess
import sys
from functools import partial
from pathlib import Path

RUNNER = Path(__file__).resolve().parent.parent / "deploy" / "verify-runner"
sys.path.insert(0, str(RUNNER))

from tld_verify_runner import config as config_module  # noqa: E402
from tld_verify_runner import launcher  # noqa: E402
from tld_verify_runner.engine import Engine  # noqa: E402


def accept_everyone(sock, config, engine, **_):
    """The test-only authenticator: the socket directory of the test is the boundary."""


def limited_run(limit: float, *args, **kwargs):
    kwargs["timeout"] = min(kwargs.get("timeout") or limit, limit)
    return subprocess.run(*args, **kwargs)


def main(argv: list[str]) -> int:
    mode = os.environ.get("VERIFY_RUNNER_WRAPPER_AUTH")
    if mode not in ("none", "real"):
        print("wrapper: VERIFY_RUNNER_WRAPPER_AUTH must be none or real", file=sys.stderr)
        return 2
    if os.geteuid() == 0:
        print("wrapper: test only; it does not run as root", file=sys.stderr)
        return 2
    if mode == "none":
        print("wrapper: TEST ONLY, peer authentication is disabled", file=sys.stderr, flush=True)
    if "LISTEN_FDS" in os.environ:
        os.environ["LISTEN_PID"] = str(os.getpid())
    authenticator = launcher.authenticate if mode == "real" else accept_everyone
    factory = partial(Engine, package_owner=os.getuid())
    if "VERIFY_RUNNER_WRAPPER_CALL_TIMEOUT" in os.environ:
        limit = float(os.environ["VERIFY_RUNNER_WRAPPER_CALL_TIMEOUT"])
        factory = lambda config: Engine(config, run=partial(limited_run, limit), package_owner=os.getuid())  # noqa: E731
    return launcher.main(argv, load_config=partial(config_module.load, require_root=False),
                         engine_factory=factory, authenticator=authenticator)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

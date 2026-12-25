"""Shared setup for the verify-runner tests: the runner package on `sys.path`, an example configuration, requests."""
from __future__ import annotations

import copy
import json
import sys

from conftest import ROOT

RUNNER = ROOT / "deploy" / "verify-runner"
if str(RUNNER) not in sys.path:
    sys.path.insert(0, str(RUNNER))

SCRATCH = "/tmp"
WORKTREES = "/srv/worktrees"
GIB = 1024**3
MIB = 1024**2

# The example values of plan 153, section 3.3.
EXAMPLE_LAUNCHER = {
    "image": "sha256:" + "ab" * 32,
    "workload_uid": 1000,
    "workload_gid": 1000,
    "compose_project": "example",
    "compose_service": "controller",
    "worktree_root": WORKTREES,
    "scratch_root": SCRATCH,
    "slice": "tldverify.slice",
    "unit": {"memory_bytes": 2 * GIB, "processes": 64, "cpus": 1},
    "max": {"seconds": 7200, "log_bytes": 64 * MIB, "scratch_bytes": 512 * MIB},
    "accept_piped_core": False,
    "ro_mounts": [{"source": "/opt/tools", "target": "/opt/tools"}],
    "python": "/usr/bin/python3",
    "docker": "/usr/bin/docker",
    "package_dir": "/usr/local/lib/tld-verify-runner",
}
LIMITS = {"seconds": 3600, "log_bytes": 16777216, "memory_bytes": 2 * GIB, "scratch_bytes": 512 * MIB,
          "processes": 64, "cpus": 1}


def launcher_config(**changes):
    data = copy.deepcopy(EXAMPLE_LAUNCHER)
    data.update(changes)
    return data


def write_config(path, data, mode=0o644):
    path.write_text(json.dumps(data))
    path.chmod(mode)
    return path


def env_for(home, **extra):
    return {"HOME": home, "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "TMPDIR": home, "GIT_ALLOW_PROTOCOL": "",
            "OPENSPEC_TELEMETRY": "0", "CI": "1", "TLD_WORKER_LIMITS": json.dumps(LIMITS), **extra}


def verify_request():
    project = f"{SCRATCH}/tld-verify-ab12_cd/project"
    home = f"{SCRATCH}/tld-verify-ab12_cd/runtime"
    return {"v": 1, "shape": "tree", "project": project, "home": home, "argv": [project + "/.venv/bin/python", "-m", "pytest"],
            "env": env_for(home, TLD_VERIFY_SEED=home + "/seed"), "limits": dict(LIMITS)}


def retire_request(kind="retire"):
    project = f"{SCRATCH}/tld-{kind}-xy_9/tree"
    home = f"{SCRATCH}/tld-offline-q1w2"
    return {"v": 1, "shape": "tree", "project": project, "home": home,
            "argv": ["node", "/opt/pkg/bin/openspec.js", "validate"], "env": env_for(home), "limits": dict(LIMITS)}


def worktree_request():
    project = f"{WORKTREES}/run1/main"
    home = f"{SCRATCH}/tld-worktree-seed-k3j4"
    argv = ["/bin/sh", "-ec", 'cd -- "$1" && exec "$2"', "prepare", project, home + "/seed/bin/prepare-env"]
    return {"v": 1, "shape": "worktree", "project": project, "home": home, "argv": argv, "env": env_for(home),
            "limits": dict(LIMITS)}

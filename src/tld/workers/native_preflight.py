"""Checks that run before a native execution creates any ledger or worktree (plan 143, sections 3.7b and 3.11)."""
import subprocess
import urllib.error
import urllib.request
from dataclasses import asdict

import tld
from tld.install import assets as installed, state
from tld.roles import dispatch
from tld.workers.local import UNAVAILABLE_ROLES
from tld.workers import opencode_run, verify_seed
from tld.workers.repository import Blocked, NeedsHuman


def _assets(config):
    result = state.check(config.assets_dir)
    if result.manifest is None or result.problems:
        first = result.problems[0] if result.problems else (installed.MANIFEST, "missing")
        raise Blocked("native preflight: the OpenCode assets are not installed or are not consistent "
                      f"({first[0]}: {first[1]})")
    return result.manifest["version"]


def _opencode(config):
    try:
        done = subprocess.run([str(config.executable), "--version"], stdin=subprocess.DEVNULL, capture_output=True,
                              timeout=30, env=opencode_run.environment(config))  # no server password, no credential
        actual = done.stdout[:256].decode("utf-8", "replace").strip() if done.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        actual = ""
    if actual != config.opencode_version:
        if not actual.isprintable() or "\n" in actual:
            actual = repr(actual[:64])
        raise Blocked(f"native preflight: OpenCode {actual} differs from the configured {config.opencode_version}")
    return actual


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # a redirect is an answer of the loopback server; it is never followed


def _server(config):
    try:
        urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect).open(config.server, timeout=5).close()
    except urllib.error.HTTPError:
        return  # any HTTP answer counts
    except (urllib.error.URLError, OSError, ValueError):
        raise Blocked(f"native preflight: the OpenCode server does not answer at {config.server}") from None


def check(config, project) -> dict:
    assets = _assets(config)
    if tld.__version__ != assets:
        raise Blocked(f"native preflight: tld {tld.__version__} differs from the installed assets {assets}")
    actual = _opencode(config)
    _server(config)
    facts = {"server": config.server, "opencode_version": actual, "tld_version": tld.__version__,
             "assets_version": assets, "worktree_root": str(config.worktree_root)}
    if config.verify_seed:
        try:
            found = verify_seed.digest(config.verify_seed)
        except OSError as error:
            raise Blocked(f"native preflight: verify_seed cannot be read: {error.strerror or error}") from error
        if found != config.verify_seed_sha256:
            raise NeedsHuman(verify_seed.MISMATCH)
        facts["verify_seed_sha256"] = found
    if config.supervision is not None:
        # a resume under other limits is refused: the facts are compared with the ledger's
        facts["supervision"] = asdict(config.supervision)
    return facts


def roles(profile, phases, plan_path, deviations_path, *, phase_eval=False) -> None:
    """Refuse a profile that needs a role the native route cannot run; the profile is never edited. A phase evaluation
    runs only the `implement_phase` roles."""
    everything = sorted({path for phase in phases for path in phase.edits} | {plan_path, deviations_path})
    problems = []
    for point in ("implement_phase",) if phase_eval else ("implement_phase", "implement_final", "dod"):
        seen = set()
        groups = [sorted(phase.edits) for phase in phases] if point == "implement_phase" else [everything]
        for changed in groups:
            required = dispatch.required(profile, point, changed)
            for item in required["required"]:
                if ((item["role"] in UNAVAILABLE_ROLES or item["role"] in required["disabled"]
                     or item["mode"] == "edit") and (item["role"], item["mode"]) not in seen):
                    seen.add((item["role"], item["mode"]))
                    problems.append(f"native roles: unsupported at {point}: {item['role']} ({item['mode']})")
    if problems:
        raise Blocked("; ".join(problems))

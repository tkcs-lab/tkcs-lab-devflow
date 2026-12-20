"""Pinned non-interactive OpenCode runtime and entry from an authenticated local plan."""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from install import ADAPTER, TOOLKIT, allow_installed_search, model_config, runtime_environment, session_config
from install import verify_runtime
from gateway import local_gateway
from quick import edit_permissions
from plan import context, load_approved
from tld.guard.quick import Scope
from tld.plan import local, manifest
from tld.workers.local import Job, Kind, LEVELS, MAX_SCOPE
from tld.workers.process import Invocation
from tld.workers.repository import Blocked, Change, File, Repository


class OpenCode:
    def __init__(self, project: Path, models: Path | dict[str, Path], executable="opencode"):
        project = project.resolve(strict=True)
        if project.is_relative_to(TOOLKIT) or TOOLKIT.is_relative_to(project):
            raise Blocked("the reviewed toolkit and the worker project must be separate checkouts")
        if sys.platform != "linux" or any(os.path.lexists(Path("/etc/opencode") / name)
                                          for name in ("opencode.json", "opencode.jsonc")):
            raise Blocked("local workers require Linux without system-managed OpenCode settings")
        if isinstance(models, Path):
            models = dict.fromkeys(LEVELS, models)
        if models.keys() != set(LEVELS):
            raise Blocked("configure a local model for every worker level")
        self.models = {}
        for level, path in models.items():
            path = path.resolve(strict=True)
            if path.is_relative_to(project):
                raise Blocked("worker model configuration must be outside the project")
            self.models[level] = model_config(path, allow_placeholder=False)
        # Resolve and check provenance before executing the version probe.
        found = shutil.which(executable)
        if found is None:
            raise Blocked("install the pinned OpenCode executable before starting local workers")
        binary = Path(found).resolve(strict=True)
        if binary.is_relative_to(project):
            raise Blocked("the OpenCode executable must be outside the project")
        with tempfile.TemporaryDirectory(prefix="tld-worker-version-") as scratch:
            home = Path(scratch)
            self.binary = verify_runtime(str(binary), home, runtime_environment(home))

    @contextmanager
    def prepare(self, job, project, home, prompt):
        models = self.models[job.level]
        settings = models["provider"]["bifrost"]["options"]
        upstream = urlsplit(settings["baseURL"])
        model = models["model"]
        with local_gateway(upstream.hostname, upstream.port, model=model.removeprefix("bifrost/")) as relay:
            config = json.loads(session_config((ADAPTER / "permissions.json").read_bytes(), models))
            config["provider"]["bifrost"]["options"]["baseURL"] = relay
            config.update(formatter=False, mcp={}, plugin=[])
            config["permission"].update(question="deny")
            agent = "build" if job.editable else "plan"
            if job.editable:
                scope = Scope(str(project), "", job.base, "", job.paths, {})
                config["permission"]["edit"] = edit_permissions(scope)
            config["default_agent"] = agent
            env = runtime_environment(home)
            env["GIT_DIR"] = str(home / "git-disabled")
            env["OPENCODE_CONFIG_CONTENT"] = json.dumps(config)
            allow_installed_search(home, env)
            argv = (str(self.binary), "--pure", "run", "--agent", agent, "--model", model, "--format", "json",
                    "--dir", str(project), "--", prompt)
            yield Invocation(argv, env, urlsplit(relay).port)

    def report(self, stdout):
        """Decode pinned v1 run events. Model text never supplies process state."""
        session, step, finish = None, None, None
        text = []
        try:
            for line in stdout.decode().splitlines():
                event = json.loads(line, object_pairs_hook=local.unique)
                kind, sid = event["type"], event["sessionID"]
                if not isinstance(sid, str) or not sid or session is not None and sid != session:
                    raise ValueError
                session = sid
                if kind == "error":
                    raise Blocked("OpenCode reported a session error")
                part = event["part"]
                message = part["messageID"]
                if (part["sessionID"] != sid or not isinstance(message, str) or not message
                        or part["type"] != kind.replace("_", "-").removesuffix("-use") or finish == "stop"):
                    raise ValueError
                if kind == "step_start" and step is None:
                    step, finish = message, None
                elif message != step:
                    raise ValueError
                elif kind == "step_finish" and part["reason"] in ("stop", "tool-calls"):
                    finish, step = part["reason"], None
                elif kind == "text" and isinstance(part["text"], str):
                    text.append(part["text"])
                elif kind == "tool_use" and part["state"]["status"] == "completed":
                    continue
                else:
                    raise ValueError
        except Blocked:
            raise
        except (ValueError, KeyError, TypeError, RecursionError):
            raise Blocked("malformed or unsuccessful OpenCode run events") from None
        if finish != "stop" or not text:
            raise Blocked("OpenCode did not emit a complete response")
        return "\n".join(text)


def open_phase(project: Path, state: Path, approval_id: str, branch: str, phase_id: str,
               paths: frozenset[str], *, read_paths: frozenset[str] = frozenset()) -> tuple[Repository, Job]:
    """Materialize an approved bundle locally and prepare one dependency-free phase.

    The caller passes the operator-selected literal paths within the approved manifest's scope.
    Phase state, downstream gates and import of a proposal onto the branch belong to the controller.
    """
    project = project.resolve(strict=True)
    record = load_approved(project, state, approval_id, branch)
    if record.get("source") == "plan-file":
        raise Blocked("plan-file approvals run only through implement.py")
    binding = record["binding"]
    fresh, profile = context(project, branch, binding["spec"], binding["sysml"])
    if fresh != binding:
        raise Blocked("the approved plan no longer matches the trusted default")
    repo = Repository(project, profile)
    base, candidate = binding["base"], record["candidate"]
    catalog = repo.catalog(base)
    data, _ = local.validate(candidate, profile, binding, catalog.keys(), repo.guarded)
    phase = next((p for p in data["phases"] if p["id"] == phase_id), None)
    if phase is None or phase.get("depends_on") or data.get("manual_before"):
        raise Blocked("phase is unavailable without verified dependency and manual-before evidence")
    if any(field in data and phase is data["phases"][-1] for field in ("spec_change", "sysml_change")):
        raise Blocked("the spec or architecture retirement phase needs its controller workflow")
    read_paths = read_paths | frozenset(profile["docs"].get("must_read", ()))
    if (not paths or len(paths | read_paths) > MAX_SCOPE
            or not all(any(manifest.path_matches(path, entry) for entry in phase["touches"]) for path in paths)):
        raise Blocked("literal worker paths must be within the approved phase scope")
    repo.check_scope(catalog, paths)
    bundle = {**candidate["files"], record["plan_path"]: candidate["plan"]}
    for path in bundle:
        if path in catalog or local.protected(path, profile, repo.guarded):
            raise Blocked("approved plan bundle needs new unprotected paths")
    if any(path == artifact or path.startswith(artifact + "/") or artifact.startswith(path + "/")
           for path in paths for artifact in bundle):
        raise Blocked("worker scope cannot include approved plan artifacts")
    committed_context = read_paths - bundle.keys()
    if committed_context - repo.files(catalog, committed_context).keys():
        raise Blocked("explicit worker context needs visible regular Git files")
    delta = tuple(Change(path, None, File(0o644, body.encode())) for path, body in sorted(bundle.items()))
    if os.environ.get("TLD_BOARD_URL") or os.environ.get("TLD_BOARD_TOKEN"):
        raise Blocked("the central board gates require a controller that can enforce them")
    if profile.get("project_steward"):
        raise Blocked("the project steward policy requires a controller that can enforce it")
    anchor = repo.stage(base, delta, f"Materialize approved TLD plan ({record['digest']})")
    # Check the literal Git blobs, then compare-and-create the ref. A caller never
    # resumes or overwrites a branch, even when it contains a similar plan.
    materialized = repo.files(repo.catalog(anchor), bundle.keys())
    if materialized != {change.path: change.after for change in delta}:
        raise Blocked("Git did not materialize the approved plan bytes")
    repo.git("update-ref", "--no-deref", f"refs/heads/{branch}", anchor, "0" * len(base))
    task = json.dumps({"brief": phase["brief"], "acceptance": phase["acceptance"]}, ensure_ascii=False)
    return repo, Job(Kind.IMPLEMENT, anchor, task, phase.get("worker_level") or profile["models"]["worker"],
                     paths, read_paths)

"""Retire approved change bundles and check the final Git snapshot."""
from __future__ import annotations

import json
import re
from argparse import Namespace
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from tld.guard.quick import canonical_path
from tld.ops import docs_index, spec, sysml
from tld.plan import local, manifest
from tld.workers.local import Job, Kind, State
from tld.workers.repository import Blocked, check_inputs, checked_changes, materialize, read_snapshot


def openspec_tool(package, version):
    if package is None:
        raise Blocked("spec retirement requires the administrator's preinstalled OpenSpec package")
    metadata = json.loads((package / "package.json").read_bytes())
    if metadata.get("name") != "@fission-ai/openspec" or metadata.get("version") != version:
        raise Blocked("preinstalled OpenSpec differs from the trusted profile")
    return ("node", str(package / "bin/openspec.js"))


def retire(workers, commit, phase, data, record, tool):
    repo = workers.repo
    before = repo.files(repo.catalog(commit), None)
    date = datetime.fromtimestamp(record["approved_at"], timezone.utc).date()
    with TemporaryDirectory(prefix="tld-retire-") as directory:
        tree = Path(directory) / "tree"
        materialize(tree, before)
        if ident := data.get("spec_change"):
            argv = tool + tuple(spec.build_args("archive", Namespace(id=ident)))
            if workers.offline_command(tree, argv).state != State.COMPLETED:
                raise Blocked("OpenSpec archive failed in the offline verifier")
        if ident := data.get("sysml_change"):
            if sysml.archive(tree, ident, date):
                raise Blocked("SysML archive rejected the approved overlay")
        after = read_snapshot(tree)
    paths = {p for p in before.keys() | after.keys() if before.get(p) != after.get(p)}
    if not paths or any(not any(manifest.path_matches(path, entry) for entry in phase.touches) for path in paths):
        raise Blocked("retirement changed paths outside the approved retirement scope")
    repo.check_scope(repo.catalog(commit), paths)
    return checked_changes(before, after, paths, repo.profile)


def structural_checks(workers, base, head, data, candidate, tool):
    repo = workers.repo
    docs = repo.profile["docs"]
    checks = []
    baseline = repo.catalog(base)
    with TemporaryDirectory(prefix="tld-final-") as directory:
        tree = Path(directory) / "tree"
        files = repo.files(repo.catalog(head), None)
        materialize(tree, files)
        for key, folder in (("spec_change", "openspec"), ("sysml_change", "sysml")):
            if key not in data:
                continue
            ident = data[key]
            source = f"{folder}/changes/{ident}/"
            archive = f"{folder}/changes/archive/"
            if (tree / source).exists():
                raise Blocked(f"the active {folder} change was not retired")
            name = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}-" + re.escape(ident))
            old_archives = {path.removeprefix(archive).split("/", 1)[0]
                            for path in baseline if path.startswith(archive)}
            destinations = [path for path in (tree / archive).iterdir()
                            if name.fullmatch(path.name) and path.name not in old_archives and path.is_dir()]
            if len(destinations) != 1:
                raise Blocked(f"expected exactly one retired {folder} change")
            for path, text in candidate["files"].items():
                if path.startswith(source):
                    retired = destinations[0] / path.removeprefix(source)
                    if not retired.is_file() or retired.read_bytes() != text.encode():
                        raise Blocked(f"the archived {folder} proposal differs from its approval")
        if "spec_change" in data:
            argv = tool + tuple(spec.build_args("validate", Namespace(change=None, json=False)))
            if workers.offline_command(tree, argv).state != State.COMPLETED:
                raise Blocked("final OpenSpec validation failed")
            check_inputs(tree, files)
            checks.append({"check": "OpenSpec archive and validation", "state": "completed"})
        if "sysml_change" in data:
            # The same model parser and generator used by the CLI.
            args = Namespace(change=None, json=False)
            if sysml._cmd_check(args, tree) or sysml._cmd_render(Namespace(check=True), tree):
                raise Blocked("final SysML check or render check failed")
            checks.append({"check": "SysML archive, model and render", "state": "completed"})
        if index := docs.get("index"):
            if not all(canonical_path(path) for path in (index, docs.get("adr_dir", "docs"),
                                                         docs.get("adr_index", index))):
                raise Blocked("docs index configuration must use canonical repository paths")
            cfg = {"root": tree, "index": tree / index, "docs_dir": (tree / index).parent,
                   "adr_dir": docs.get("adr_dir"), "adr_index": docs.get("adr_index"),
                   "plan_dir": docs["plan_dir"].rstrip("/")}
            errors, warnings = docs_index.check(cfg, Namespace(stale_days=0, max_claude_lines=docs_index.MAX_CLAUDE_LINES,
                                                               max_index_lines=docs_index.MAX_INDEX_LINES,
                                                               max_doc_lines=docs_index.MAX_DOC_LINES))
            checks.append({"check": "docs index", "errors": errors, "warnings": warnings})
    return checks


def review_job(profile, head, base, plan_path, checks, toolkit):
    checklist = "\n".join((toolkit / "checklists" / f"{name}.md").read_text()
                          for name in ("review", "security", "test"))
    task = (f"Review the complete integrated Git diff against the approved plan at {plan_path}. "
            "Check phase seams, acceptance and test coverage, deviations, security, docs, and archived spec "
            "scenarios and architecture changes against acceptance or tests. Assess every final check. "
            "Use the supplied evidence as observations. Return only JSON with keys verdict and findings. "
            "Use verdict approve or changes. Each finding has phase (manifest ID), path (repo-relative), "
            "detail (with line, issue and fix), and blocking (boolean). Report changes exactly when a "
            "blocking finding exists. A finding without a safe phase assignment requires human triage.\n"
            + json.dumps(checks, ensure_ascii=False) + "\n" + checklist)
    return Job(Kind.REVIEW, head, task, profile["models"]["reviewer"], against=base)


def review_findings(report):
    result = json.loads(report, object_pairs_hook=local.unique)
    if not isinstance(result, dict) or set(result) != {"verdict", "findings"}:
        raise Blocked("final review needs a structured verdict and findings")
    findings = result["findings"]
    if not isinstance(findings, list):
        raise Blocked("final review findings must be a list")
    for item in findings:
        if (not isinstance(item, dict) or set(item) != {"phase", "path", "detail", "blocking"}
                or not all(local.safe_text(item[key]) for key in ("phase", "path", "detail"))
                or not canonical_path(item["path"]) or type(item["blocking"]) is not bool):
            raise Blocked("final review finding is malformed")
    if result["verdict"] != ("changes" if any(item["blocking"] for item in findings) else "approve"):
        raise Blocked("final review verdict does not match its findings")
    return findings

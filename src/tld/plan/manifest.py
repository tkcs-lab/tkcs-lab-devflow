#!/usr/bin/env python3
"""Validate a plan's implementation manifest, for /make-plan (before it pushes) and /implement (before it starts).

    tld plan validate-manifest PLAN.md|MANIFEST.yaml [--profile .tld/toolkit.yaml] [--ref REF] [--base REF]

PLAN.md: the first fenced yaml block under the '## Implementation manifest' heading is checked.
--base REF: a version 2 `read` file must exist at that commit (or be edited by a phase it depends on).
Exit 0 (warnings go to stderr) or 1 with one error per line. Python 3.11+, PyYAML.
"""
from __future__ import annotations

import argparse
import fnmatch
import posixpath
import re
import subprocess
import sys
from pathlib import Path

import yaml

from tld.guard import protect_paths
from tld.guard._common import BUILTIN_PROTECT_ALLOW, DEFAULT_PROTECT_PATHS

HEADING = "## Implementation manifest"
LEVELS = ("strong", "standard", "fast")
WILDCARDS = "*?["
MANIFEST_VERSION = 2
TOP_KEYS = ("plan_slug", "manifest_version", "feature_branch", "tracking_issue", "spec_change", "sysml_change", "closes", "max_parallel", "manual_before",
            "manual_after", "manual", "verify_after_merge", "screenshots_after_merge", "final_checks", "phases")
ID_RE = r"[a-z0-9]+(-[a-z0-9]+)*"
# One entry per fenced manifest key: only the last phase may touch the fenced paths. The messages are the
# contract (tests quote them); `reserved` ids are refused with the same id error.
FENCES = {
    "spec_change": {
        "block": "spec", "paths": ("openspec/**",), "reserved": (),
        "id_error": "spec_change must be lower-case words joined by hyphens",
        "block_error": "spec_change needs the profile's spec block",
        "slug_warning": "spec_change differs from plan_slug",
        "middle": "phase '{pid}': touches openspec/ but only the last phase may when spec_change is set",
        "last": "last phase '{last}' must touch openspec/ when spec_change is set",
        "depend": "last phase '{last}' must depend on every other phase when spec_change is set (missing: {missing})",
        "no_change": None,
    },
    "sysml_change": {
        "block": "sysml", "paths": ("sysml/**", "docs/architecture.md", "docs/architecture.svg"),
        "reserved": ("archive",), "max_len": 100,
        "id_error": "sysml_change must be lower-case words joined by hyphens",
        "block_error": "sysml_change needs the profile's sysml block",
        "slug_warning": "sysml_change differs from plan_slug",
        "middle": ("phase '{pid}': touches sysml/ or the architecture docs but only the last phase may "
                   "when sysml_change is set"),
        "last": "last phase '{last}' must touch sysml/ when sysml_change is set",
        "depend": "last phase '{last}' must depend on every other phase when sysml_change is set (missing: {missing})",
        "no_change": ("phase '{pid}': touches sysml/ or the architecture docs but the manifest has no "
                      "sysml_change; narrow the touches or set sysml_change"),
    },
}
PHASE_KEYS = ("id", "title", "depends_on", "complexity", "touches", "brief", "acceptance", "human_gate",
              "worker_level", "worker_level_reason", "edit", "read", "verify")
V2_PHASE_KEYS = ("edit", "read", "verify")
VERIFY_KEYS = ("run", "cwd", "expect_exit")
OPEN_DECISION_RE = re.compile(r"\b(choose|decide|consider|if appropriate)\b|\be\.g\.", re.I)
HINTS = {  # legacy keys (claude-toolkit) and what replaced them
    "worker_model": "use worker_level (strong, standard or fast); tld migrate rewrites it",
    "worker_model_reason": "use worker_level_reason; tld migrate rewrites it",
    "manual_steps_artifact": "manual steps now reach the owner as asks (manual_before / manual_after); remove it",
    "manual_steps_source": "manual steps now reach the owner as asks (manual_before / manual_after); remove it",
}


def _unknown(keys, known, where: str) -> list[str]:
    out = []
    for key in keys:
        if key in known:
            continue
        hint = HINTS.get(key) or ("manual steps now reach the owner as asks; remove it"
                                  if str(key).startswith("manual_steps_") else f"known keys: {', '.join(known)}")
        out.append(f"{where}unknown key '{key}': {hint}")
    return out


def extract_manifest(text: str) -> str:
    """The yaml block under the manifest heading, or raise ValueError."""
    start = text.find(HEADING)
    if start < 0:
        raise ValueError(f"no '{HEADING}' heading: this command only runs plans that have a manifest")
    match = re.search(r"```yaml[^\n]*\n(.*?)\n```", text[start:], re.S)
    if not match:
        raise ValueError(f"no fenced ```yaml block under '{HEADING}'")
    return match.group(1)


def _nonempty(value) -> bool:
    return bool(value) and (not isinstance(value, str) or bool(value.strip()))


def _static_prefix(pattern: str) -> str:
    cut = min((pattern.find(c) for c in WILDCARDS if c in pattern), default=len(pattern))
    return pattern[:cut]


def _norm(path: str) -> str:
    return path.strip().removeprefix("./")


def literal_path(entry) -> bool:
    """True when `entry` is one literal repository path: no wildcard, no trailing or leading '/', no backslash,
    no '.', '..' or empty segment, no surrounding whitespace."""
    if not isinstance(entry, str) or not entry or entry != entry.strip() or not entry.isprintable():
        return False
    if any(c in entry for c in WILDCARDS) or entry.endswith("/") or entry.startswith("/") or "\\" in entry:
        return False
    return all(seg not in ("", ".", "..") for seg in entry.split("/"))


def manifest_version(manifest) -> tuple[int, list[str]]:
    """The manifest version (1 when absent) and the errors of the `manifest_version` key."""
    if not isinstance(manifest, dict) or "manifest_version" not in manifest:
        return 1, []
    value = manifest["manifest_version"]
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        return 1, ["manifest_version must be 1 or 2"]
    if value > MANIFEST_VERSION:
        return value, [f"manifest_version {value} is newer than this tld supports ({MANIFEST_VERSION})"]
    return value, []


def retirement_phase(manifest) -> str | None:
    """The id of the last phase when `spec_change` or `sysml_change` is set, else None."""
    if not isinstance(manifest, dict) or not (manifest.get("spec_change") or manifest.get("sysml_change")):
        return None
    phases = manifest.get("phases")
    if isinstance(phases, list) and phases and isinstance(phases[-1], dict):
        pid = phases[-1].get("id")
        return pid if isinstance(pid, str) else None
    return None


def path_exists(path: str, tracked, manifest, plan_dir: str) -> bool:
    """True when `path` is in `tracked` (the paths at the base commit) or belongs to the plan's own bundle
    (committed with the plan, not at the base): openspec/changes/<plan_slug>/, sysml/changes/<plan_slug>/ and
    <plan_dir>/<tracking_issue or plan_slug>/."""
    if tracked is not None and path in tracked:
        return True
    manifest = manifest if isinstance(manifest, dict) else {}
    slug = manifest.get("plan_slug")
    issue = manifest.get("tracking_issue")
    prefixes = []
    if isinstance(slug, str) and slug:
        prefixes += [f"openspec/changes/{slug}/", f"sysml/changes/{slug}/"]
    name = issue if isinstance(issue, int) and not isinstance(issue, bool) and issue else slug
    if name:
        prefixes.append(f"{plan_dir.rstrip('/')}/{name}/")
    return any(path.startswith(prefix) for prefix in prefixes)


def path_matches(path: str, pattern: str) -> bool:
    """True when the file `path` is named by one `touches` entry.

    The one glob semantics of the toolkit (the overlap check below and scope_check.py share it):
    an entry is a literal path, a directory prefix ending in '/', or an fnmatch glob. In a glob
    `*` and `**` both match across '/', so `src/**/x.py` needs at least one directory between
    `src/` and `x.py`.
    """
    path, pattern = _norm(path), _norm(pattern)
    if path == pattern:
        return True
    if any(c in pattern for c in WILDCARDS):
        return fnmatch.fnmatchcase(path, pattern)
    return pattern.endswith("/") and path.startswith(pattern)


def paths_overlap(a: str, b: str) -> bool:
    """True when two `touches` entries could name the same file."""
    a, b = _norm(a), _norm(b)
    if a == b:
        return True
    a_glob, b_glob = any(c in a for c in WILDCARDS), any(c in b for c in WILDCARDS)
    if a_glob and b_glob:
        pa, pb = _static_prefix(a), _static_prefix(b)
        return pa.startswith(pb) or pb.startswith(pa)
    if a_glob:
        return path_matches(b, a)
    if b_glob:
        return path_matches(a, b)
    return path_matches(b, a) or path_matches(a, b)


def _protect_patterns(profile: dict | None) -> list[str]:
    """The patterns of the effective protect list that contain a '/' (a slash-less pattern is left out: see plan 3.6)."""
    hooks = (profile or {}).get("hooks")
    listed = hooks.get("protect_paths") if isinstance(hooks, dict) else None
    patterns = listed if isinstance(listed, list) else DEFAULT_PROTECT_PATHS
    return [p for p in patterns if isinstance(p, str) and "/" in p]


def _protect_allow(profile: dict | None) -> list[str]:
    hooks = (profile or {}).get("hooks")
    extra = hooks.get("protect_paths_allow") if isinstance(hooks, dict) else None
    return list(BUILTIN_PROTECT_ALLOW) + [p for p in (extra if isinstance(extra, list) else []) if isinstance(p, str)]


def _protected_touch(entry: str, patterns: list[str], allow: list[str]) -> str | None:
    """'is' or 'could name' when a touches entry names a protected path, else None."""
    name = _norm(entry)
    if name.endswith("/"):
        name += "**"
    if not name or any(protect_paths.matches(a, name) for a in allow):
        return None
    if any(c in name for c in WILDCARDS):
        return "could name" if any(paths_overlap(name, p) for p in patterns) else None
    return "is" if any(protect_paths.matches(p, name) for p in patterns) else None


def _reach(phases: dict[str, list[str]]) -> dict[str, set[str]]:
    """For each phase id, every phase it depends on, directly or not."""
    memo: dict[str, set[str]] = {}

    def visit(pid: str, trail: tuple[str, ...]) -> set[str]:
        if pid in memo:
            return memo[pid]
        out: set[str] = set()
        for dep in phases.get(pid, []):
            if dep in phases and dep not in trail:
                out.add(dep)
                out |= visit(dep, trail + (pid,))
        memo[pid] = out
        return out

    for pid in phases:
        visit(pid, ())
    return memo


def find_cycle(phases: dict[str, list[str]]) -> list[str] | None:
    state: dict[str, int] = {}

    def dfs(pid: str, stack: list[str]) -> list[str] | None:
        state[pid] = 1
        for dep in phases.get(pid, []):
            if dep not in phases:
                continue
            if state.get(dep) == 1:
                return stack[stack.index(dep):] + [dep] if dep in stack else [pid, dep]
            if dep not in state:
                found = dfs(dep, stack + [dep])
                if found:
                    return found
        state[pid] = 2
        return None

    for pid in phases:
        if pid not in state:
            found = dfs(pid, [pid])
            if found:
                return found
    return None


def _names_record_file(last: str) -> bool:
    """True when the last segment of a glob is plan.md or deviations.md, or a glob that picks one of them by
    more than its extension (`plan.*`, `*an.md`, `[p]lan.md`); `*.md` and `plugin*.md` do not."""
    if last in ("plan.md", "deviations.md"):
        return True
    if not any(c in last for c in WILDCARDS):
        return False
    literal = re.sub(r"[*?\[\]!]", "", re.sub(r"\.\w+$", "", last))
    return len(literal) >= 2 and any(fnmatch.fnmatchcase(f, last) for f in ("plan.md", "deviations.md"))


def _is_plan_record(entry: str, plan_dir: str, known: tuple[str, ...] = ()) -> bool:
    """True when a touches entry grants write scope over <plan_dir>/<slug>/plan.md or deviations.md.

    `known` are the names a plan's record directory can have: its plan_slug and its tracking_issue number.
    The entry is judged with `path_matches`, the matcher that enforces scope, so globs (`docs/plans/*`,
    `**/plan.md`), directory prefixes (`docs/plans/14/`), whitespace and `..` spellings count. The records
    tried are those of the known names, of a placeholder and of the name the entry itself gives (under a
    `plan_dir` of two or more segments).

    Left alone on purpose: `<plan_dir>/` and any directory above it (`docs/` for `docs/plans`), and a glob that
    does not aim at the records (`docs/*.md`, `docs/adr/**` under a `plan_dir` of `docs`). A glob aims when its
    literal prefix is inside `plan_dir` (two or more segments), names a known name as a path segment
    (`docs/14*`, `**/demo/*`), picks plan.md or deviations.md by more than the extension, or is `*`/`**`. Such broad entries are not caught here: the merge review of an
    implement run is the control for them."""
    name = _norm(entry)
    if not name:
        return False
    base = plan_dir.rstrip("/")
    wild = any(c in name for c in WILDCARDS)
    if not wild:
        name = posixpath.normpath(name) + ("/" if name.endswith("/") else "")
    if (base + "/").startswith(name) and name.endswith("/"):
        return False  # plan_dir/ itself or a strict ancestor of it
    if re.fullmatch(re.escape(base) + r"/[^/]+/(plan|deviations)\.md", name):
        return True
    def clean(seg: str) -> str:
        return re.sub(r"[*?\[\]]+", "a", seg)
    parts = name.split("/")
    slugs = {"x", *known}
    depth = len(base.split("/"))
    if depth >= 2 and len(parts) > depth:
        slugs.add(clean(parts[depth]))
    if len(parts) >= 2 and re.search(r"[A-Za-z]", parts[-1]):
        slugs.add(clean(parts[-2]))
    if wild:
        prefix = _static_prefix(name)
        aims = ((depth >= 2 and prefix.startswith(base + "/")) or any(prefix.startswith(f"{base}/{k}/") for k in known)
                or any(re.search(r"(^|/)" + re.escape(k), name) for k in known)
                or _names_record_file(parts[-1]) or all(seg in ("*", "**") for seg in parts))
        if not aims:
            return False
    return any(path_matches(f"{base}/{sl}/{f}", name) for sl in slugs for f in ("plan.md", "deviations.md"))


def _path_list(pid: str, ph: dict, key: str, errors: list[str]) -> list[str] | None:
    """The entries of a version 2 `edit` or `read` list (None when absent or not a list); reports its errors."""
    if key not in ph:
        errors.append(f"phase '{pid}': manifest_version 2 needs an edit list" if key == "edit"
                      else f"phase '{pid}': manifest_version 2 needs a read list (it may be empty)")
        return None
    value = ph[key]
    if not isinstance(value, list):
        errors.append(f"phase '{pid}': {key} must be a list of paths")
        return None
    seen: set = set()
    out = []
    for entry in value:
        if not literal_path(entry):
            errors.append(f"phase '{pid}': {key} '{entry}' is not a literal path")
        elif entry in seen:
            errors.append(f"phase '{pid}': {key} '{entry}' is listed twice")
        else:
            seen.add(entry)
            out.append(entry)
    return out


def _check_v2_phase(pid: str, ph: dict, errors: list[str], warnings: list[str], retire: bool = False) -> None:
    """The version 2 keys of one phase: `edit`, `read`, `verify` and the open-decision warning of the brief."""
    edit = _path_list(pid, ph, "edit", errors)
    if edit is not None:
        touches = ph.get("touches")
        touches = touches if isinstance(touches, list) else []
        for entry in edit:
            if not any(isinstance(t, str) and path_matches(entry, t) for t in touches):
                errors.append(f"phase '{pid}': edit '{entry}' is outside touches")
        if ph["edit"] == [] and not retire:
            errors.append(f"phase '{pid}': edit must not be empty")
    _path_list(pid, ph, "read", errors)

    verify = ph.get("verify")
    if verify is None or verify == []:
        errors.append(f"phase '{pid}': manifest_version 2 needs at least one verify entry")
    elif not isinstance(verify, list):
        errors.append(f"phase '{pid}': verify must be a list of mappings")
    else:
        for i, entry in enumerate(verify):
            where = f"phase '{pid}': verify[{i}]"
            if not isinstance(entry, dict):
                errors.append(f"{where} must be a mapping")
                continue
            for key in entry:
                if key not in VERIFY_KEYS:
                    errors.append(f"{where} unknown key '{key}'")
            run = entry.get("run")
            if not isinstance(run, str) or not run.strip() or "\n" in run.strip() or "\r" in run:
                errors.append(f"{where} needs a non-empty run command")
            elif run.split()[0] == "dispatch":
                errors.append(f"{where} must not use dispatch")
            elif " (cwd: " in run:
                errors.append(f"{where} run must not contain ' (cwd: '")
            if "cwd" in entry:
                cwd = entry["cwd"]
                if not (cwd == "." or (literal_path(cwd) and not any(c in cwd for c in "$`~"))):
                    errors.append(f"{where} cwd must be a relative path inside the repository")
            if "expect_exit" in entry:
                code = entry["expect_exit"]
                if not isinstance(code, int) or isinstance(code, bool) or not 0 <= code <= 125:
                    errors.append(f"{where} expect_exit must be an integer from 0 to 125")

    brief = ph.get("brief")
    if isinstance(brief, str):
        found = OPEN_DECISION_RE.search(brief)
        if found:
            warnings.append(f"phase '{pid}': the brief leaves a decision open ('{found.group(0)}'); spell it out")


def tracked_paths(base: str, repo: str | None = None) -> frozenset[str]:
    """The paths of the tree at `base` (a git ref), listed with git run in `repo`; ValueError when it cannot be listed."""
    try:
        done = subprocess.run(["git", "ls-tree", "-r", "--name-only", "-z", "--end-of-options", base],
                              capture_output=True, text=True, cwd=repo, timeout=60)
        failed = done.returncode != 0
    except (OSError, UnicodeError, subprocess.SubprocessError):
        failed = True
    if failed:
        raise ValueError(f"cannot list paths at '{base}'")
    return frozenset(p for p in done.stdout.split("\0") if p)


def validate(manifest, profile: dict | None = None, *, plan_dir: str = "docs/plans",
             tracked=None) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []
    if not isinstance(manifest, dict):
        return ["the manifest must be a YAML mapping"], []

    errors += _unknown(manifest, TOP_KEYS, "")
    version, version_errors = manifest_version(manifest)
    errors += version_errors
    retire = retirement_phase(manifest)
    for key in ("plan_slug", "feature_branch", "phases"):
        if not _nonempty(manifest.get(key)):
            errors.append(f"missing required key '{key}'")
    branch = manifest.get("feature_branch")
    if isinstance(branch, str) and profile:
        types = profile.get("git", {}).get("branch_types")
        if types and branch.split("/")[0] not in types:
            errors.append(
                f"feature_branch '{branch}' does not start with one of {', '.join(t + '/' for t in types)} "
                f"(git.branch_pattern: {profile['git'].get('branch_pattern', '<type>/<kebab-case>')})"
            )
    mp = manifest.get("max_parallel")
    if mp is not None and (not isinstance(mp, int) or isinstance(mp, bool) or mp < 1):
        errors.append("max_parallel must be a positive integer")
    def _pos_int(v):
        return isinstance(v, int) and not isinstance(v, bool) and v >= 1

    ti = manifest.get("tracking_issue")
    if "tracking_issue" in manifest and not _pos_int(ti):
        errors.append("tracking_issue must be a positive integer")
    if "closes" in manifest:
        cl = manifest["closes"]
        if not (isinstance(cl, list) and all(_pos_int(x) for x in cl)):
            errors.append("closes must be a list of positive integers")
        elif _pos_int(ti) and ti in cl:
            warnings.append("closes contains tracking_issue")
    fences_on: list[str] = []
    for key, fence in FENCES.items():
        if key not in manifest:
            continue
        val = manifest[key]
        if not (isinstance(val, str) and re.fullmatch(ID_RE, val)) or val in fence["reserved"] \
                or len(val) > fence.get("max_len", len(val)):
            errors.append(fence["id_error"])
            continue
        fences_on.append(key)
        if profile is not None and not isinstance(profile.get(fence["block"]), dict):
            errors.append(fence["block_error"])
        if val != manifest.get("plan_slug"):
            warnings.append(fence["slug_warning"])
    for key in ("verify_after_merge", "final_checks"):
        if key in manifest and not (isinstance(manifest[key], list) and all(isinstance(x, str) for x in manifest[key])):
            errors.append(f"'{key}' must be a list of strings")

    manual_after_key = "manual_after" if "manual_after" in manifest else "manual"
    for key, required in (("manual_before", ("id", "title", "why", "done_when")), (manual_after_key, ("id", "title", "why"))):
        items = manifest.get(key) or []
        if not isinstance(items, list):
            errors.append(f"'{key}' must be a list")
            continue
        for i, item in enumerate(items):
            if not isinstance(item, dict):
                errors.append(f"{key}[{i}] must be a mapping")
                continue
            for field in required:
                if not _nonempty(item.get(field)):
                    errors.append(f"{key}[{i}] ({item.get('id', '?')}) is missing '{field}'")

    phases = manifest.get("phases")
    if not isinstance(phases, list) or not phases:
        errors.append("'phases' must be a non-empty list")
        return errors, warnings

    protect, allow = _protect_patterns(profile), _protect_allow(profile)
    ids: list[str] = []
    deps: dict[str, list[str]] = {}
    touches: dict[str, list[str]] = {}
    v2_edit: dict[str, list[str]] = {}
    v2_read: dict[str, list[str]] = {}
    for i, ph in enumerate(phases):
        if not isinstance(ph, dict):
            errors.append(f"phases[{i}] must be a mapping")
            continue
        pid = ph.get("id")
        if not _nonempty(pid) or not isinstance(pid, str):
            errors.append(f"phases[{i}] is missing 'id'")
            continue
        if pid in ids:
            errors.append(f"duplicate phase id '{pid}'")
        ids.append(pid)
        errors += _unknown(ph, PHASE_KEYS, f"phase '{pid}': ")
        if version == 2:
            _check_v2_phase(pid, ph, errors, warnings, retire=(pid == retire))
            for key, store in (("edit", v2_edit), ("read", v2_read)):
                if isinstance(ph.get(key), list):
                    store[pid] = [x for x in ph[key] if literal_path(x)]
        elif not version_errors:
            for key in V2_PHASE_KEYS:
                if key in ph:
                    errors.append(f"phase '{pid}': '{key}' needs manifest_version: 2")
        for field in ("title", "brief", "acceptance"):
            if not _nonempty(ph.get(field)):
                errors.append(f"phase '{pid}' is missing '{field}'")
        if "acceptance" in ph and _nonempty(ph["acceptance"]) and not isinstance(ph["acceptance"], list):
            errors.append(f"phase '{pid}': 'acceptance' must be a list")
        cx = ph.get("complexity")
        if cx is not None and cx not in ("S", "M"):
            errors.append(f"phase '{pid}': complexity must be S or M (got {cx!r}); there is no L, split the phase")
        wl = ph.get("worker_level")
        if wl is not None and wl not in LEVELS:
            errors.append(f"phase '{pid}': worker_level must be one of {', '.join(LEVELS)} (got {wl!r})")
        if wl == "strong" and not _nonempty(ph.get("worker_level_reason")):
            errors.append(f"phase '{pid}': worker_level: strong needs a worker_level_reason")
        if wl == "fast" and cx != "S":
            errors.append(f"phase '{pid}': worker_level: fast needs complexity S")
        d = ph.get("depends_on") or []
        if not isinstance(d, list):
            errors.append(f"phase '{pid}': depends_on must be a list")
            d = []
        deps[pid] = [x for x in d if isinstance(x, str)]
        t = ph.get("touches")
        if t is not None and not (isinstance(t, list) and all(isinstance(x, str) for x in t)):
            errors.append(f"phase '{pid}': touches must be a list of paths")
        else:
            touches[pid] = t or []
            known = tuple(str(v) for v in (manifest.get("plan_slug"), manifest.get("tracking_issue"))
                          if v and not isinstance(v, bool))
            for entry in t or []:
                if _is_plan_record(entry, plan_dir, known):
                    errors.append(f"phase '{pid}': touches '{entry}' is a plan record; "
                                  "a phase never edits a plan or its deviations file")
                kind = _protected_touch(entry, protect, allow)
                if kind:
                    warnings.append(
                        f"phase '{pid}': touches '{entry}' {kind} a protected path; a phase never edits it. "
                        "Its brief reports a protected-change instead (playbooks/policies/protected-changes.md)")
        if "human_gate" in ph and not isinstance(ph["human_gate"], bool):
            errors.append(f"phase '{pid}': human_gate must be true or false")

    for pid, ds in deps.items():
        for dep in ds:
            if dep not in ids:
                errors.append(f"phase '{pid}': depends_on names unknown phase '{dep}'")
            elif dep == pid:
                errors.append(f"phase '{pid}' depends on itself")

    cycle = find_cycle(deps)
    if cycle:
        errors.append("dependency cycle: " + " -> ".join(cycle))
        return errors, warnings

    reach = _reach(deps)
    def _fenced(pid: str, fence: dict) -> bool:
        return any(paths_overlap(e, p) for e in touches.get(pid, []) for p in fence["paths"])

    if ids:
        last = ids[-1]
        for key in fences_on:
            fence = FENCES[key]
            for pid in ids[:-1]:
                if _fenced(pid, fence):
                    errors.append(fence["middle"].format(pid=pid))
            if not _fenced(last, fence):
                errors.append(fence["last"].format(last=last))
            missing = [x for x in ids[:-1] if x not in reach.get(last, set())]
            if missing:
                errors.append(fence["depend"].format(last=last, missing=", ".join(missing)))
    for key, fence in FENCES.items():
        if (fence["no_change"] and key not in manifest and profile is not None
                and isinstance(profile.get(fence["block"]), dict)):
            for pid in ids:
                if _fenced(pid, fence):
                    errors.append(fence["no_change"].format(pid=pid))
    for i, a in enumerate(ids):
        for b in ids[i + 1:]:
            if b in reach.get(a, set()) or a in reach.get(b, set()):
                continue
            for pa in touches.get(a, []):
                for pb in touches.get(b, []):
                    if paths_overlap(pa, pb):
                        errors.append(
                            f"phases '{a}' and '{b}' can run at the same time but both touch "
                            f"'{pa}' / '{pb}': add a depends_on edge or split the path"
                        )
    if version == 2:
        for pid in ids:
            for path in v2_read.get(pid, []):
                if tracked is None or path_exists(path, tracked, manifest, plan_dir):
                    continue
                if any(path in v2_edit.get(dep, []) for dep in reach.get(pid, set())):
                    continue
                errors.append(f"phase '{pid}': read '{path}' does not exist at the base commit")
        for i, a in enumerate(ids):
            for b in ids[i + 1:]:
                if {a, b} & (reach.get(a, set()) | reach.get(b, set())):
                    continue
                for reader, writer in ((a, b), (b, a)):
                    for path in v2_read.get(reader, []):
                        if path in v2_edit.get(writer, []):
                            warnings.append(
                                f"phases '{a}' and '{b}' can run at the same time but '{reader}' reads '{path}' "
                                f"that '{writer}' edits; the controller runs them one after the other")
    for pid in ids:
        if not touches.get(pid):
            warnings.append(f"phase '{pid}' has no 'touches'; overlap with parallel phases cannot be checked")
    return errors, warnings


def read_first_paths(brief) -> list[str]:
    """The literal paths of a brief's `Read first:` line (its first line), in order, unique.

    The tokens are split on commas and whitespace and stripped of backticks, quotes, parentheses and a trailing
    '.' or ';'; one is kept when it is a literal path and contains '/' or '.'."""
    if not isinstance(brief, str):
        return []
    first = brief.lstrip().split("\n", 1)[0].strip()
    if not first.startswith("Read first:"):
        return []
    out: list[str] = []
    for token in re.split(r"[,\s]+", first[len("Read first:"):]):
        token = token.strip("`'\"()").rstrip(".;").strip("`'\"()")
        if literal_path(token) and ("/" in token or "." in token) and token not in out:
            out.append(token)
    return out


def derive_scopes(manifest, tracked=None, plan_dir: str = "docs/plans") -> dict:
    """Each phase id, in manifest order, to {"edit": [...], "read": [...]} (sorted, unique).

    A version 2 manifest reads its `edit` and `read` lists. A version 1 manifest takes `edit` from its literal
    `touches` (a glob raises ValueError, except in the retirement phase) and `read` from the `Read first:` line."""
    version, _ = manifest_version(manifest)
    phases = [ph for ph in manifest["phases"]]
    retire = retirement_phase(manifest)
    edits: dict[str, list[str]] = {}
    for ph in phases:
        pid = ph["id"]
        if version == 2:
            if "edit" not in ph:
                raise ValueError(f"phase '{pid}': manifest_version 2 needs an edit list")
            if "read" not in ph:
                raise ValueError(f"phase '{pid}': manifest_version 2 needs a read list (it may be empty)")
            for key in ("edit", "read"):
                if not isinstance(ph[key], list):
                    raise ValueError(f"phase '{pid}': {key} must be a list of paths")
            edits[pid] = sorted(set(ph["edit"]))
        else:
            literal = []
            for entry in ph.get("touches") or []:
                if literal_path(entry):
                    literal.append(entry)
                elif pid != retire:
                    raise ValueError(f"phase '{pid}': touches '{entry}' is not a literal path; "
                                     "use --scopes or rewrite the plan as manifest_version 2")
            edits[pid] = sorted(set(literal))
    reach = _reach({ph["id"]: [d for d in (ph.get("depends_on") or []) if isinstance(d, str)] for ph in phases})
    out: dict = {}
    for ph in phases:
        pid = ph["id"]
        if version == 2:
            candidates = ph["read"]
        else:
            candidates = []
            for path in read_first_paths(ph.get("brief")):
                if tracked is not None and not (path_exists(path, tracked, manifest, plan_dir)
                                                or any(path in edits.get(dep, []) for dep in reach.get(pid, set()))):
                    continue
                candidates.append(path)
        out[pid] = {"edit": edits[pid], "read": sorted(set(candidates) - set(edits[pid]))}
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("plan")
    ap.add_argument("--profile", help="resolved or raw .tld/toolkit.yaml, to check feature_branch against git.branch_types")
    ap.add_argument("--ref", help="the branch the plan file is on: it may only be on main or on its own feature branch")
    ap.add_argument("--base", help="a commit: every version 2 `read` file must exist at it (or be edited by an earlier phase)")
    args = ap.parse_args(argv)

    path = Path(args.plan)
    if not path.is_file():
        print(f"manifest: no such file '{path}'", file=sys.stderr)
        return 1
    text = path.read_text()
    try:
        raw = extract_manifest(text) if path.suffix == ".md" else text
        manifest = yaml.safe_load(raw)
    except ValueError as exc:
        print(f"manifest: {exc}", file=sys.stderr)
        return 1
    except yaml.YAMLError as exc:
        print(f"manifest: not valid YAML: {exc}", file=sys.stderr)
        return 1

    profile = None
    if args.profile:
        from tld.profile import resolve as rs
        loaded = rs.load(args.profile, fetch=False, file_checks=False)  # trusted clamp: protect_paths_allow from main
        if loaded.errors:
            for e in loaded.errors:
                print(f"manifest: toolkit.yaml: {e}", file=sys.stderr)
            return 1
        profile = loaded.profile
    plan_dir = "docs/plans"
    main_branch = "main"
    if isinstance(profile, dict):
        docs, git = profile.get("docs"), profile.get("git")
        if isinstance(docs, dict) and docs.get("plan_dir"):
            plan_dir = str(docs["plan_dir"])
        if isinstance(git, dict) and git.get("main_branch"):
            main_branch = str(git["main_branch"])
    tracked = None
    if args.base is not None:
        try:
            tracked = tracked_paths(args.base)
        except ValueError as exc:
            print(f"manifest: {exc}", file=sys.stderr)
            return 1
    errors, warnings = validate(manifest, profile, plan_dir=plan_dir.rstrip("/") or plan_dir, tracked=tracked)
    for w in warnings:
        print(f"manifest: warning: {w}", file=sys.stderr)
    for e in errors:
        print(f"manifest: {e}", file=sys.stderr)
    if errors:
        return 1
    if args.ref is not None:
        ref = args.ref.strip()
        if not ref:
            print("manifest: --ref is empty", file=sys.stderr)
            return 1
        if ref == "plan/" + manifest["plan_slug"]:
            print(f"manifest: old-layout plan on '{ref}' (deprecated)", file=sys.stderr)
        elif ref not in (main_branch, manifest["feature_branch"]):
            print(f"manifest: the plan is on '{ref}', but it may only be on '{main_branch}' "
                  f"or on its own feature branch '{manifest['feature_branch']}'", file=sys.stderr)
            return 1
    n = len(manifest["phases"])
    print(f"manifest: OK ({manifest['plan_slug']}, {n} phase{'s' if n != 1 else ''})")
    return 0


if __name__ == "__main__":
    sys.exit(main())

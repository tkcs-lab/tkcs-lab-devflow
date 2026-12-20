"""Deterministic validation and authenticated local approval records."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import unicodedata

import yaml

from tld.guard import protect_paths, secret_scan
from tld.guard._common import BUILTIN_PROTECT_ALLOW, DEFAULT_PROTECT_PATHS
from tld.guard.quick import canonical_path
from tld.plan import manifest, summary

MAX_CANDIDATE = 512_000
APPROVAL_SECONDS = 24 * 60 * 60
VERSION = 1
PLAN_FILE_VERSION = 2
SUPPORTED = (1, 2)
NEVER = (".git", ".git/**", ".mcp.json", ".claude/settings*.json", ".claude/hooks/**",
         ".opencode/**", "opencode.json", "opencode.jsonc")


class Invalid(ValueError):
    """The candidate or approval failed a local planning gate."""


def unique(items):
    result = dict(items)
    if len(result) != len(items):
        raise Invalid("duplicate key")
    return result


class ManifestLoader(yaml.SafeLoader):
    def compose_node(self, parent, index):
        if self.check_event(yaml.AliasEvent):
            raise Invalid("manifest aliases are not supported")
        return super().compose_node(parent, index)

    def construct_mapping(self, node, deep=False):
        return unique(self.construct_pairs(node, deep=deep))


def encode(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


def digest(value):
    return hashlib.sha256(encode(value)).hexdigest()


def safe_text(text):
    return (isinstance(text, str) and bool(text.strip())
            and all(c in "\n\t" or unicodedata.category(c) not in summary.UNSAFE for c in text)
            and not secret_scan.scan_text(text, skip_marked=False))


def read_candidate(raw):
    if len(raw) > MAX_CANDIDATE:
        raise Invalid("candidate exceeds the submission limit")
    candidate = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    if (not isinstance(candidate, dict) or set(candidate) != {"plan", "files", "sysml_remove"}
            or not safe_text(candidate["plan"]) or not isinstance(candidate["files"], dict)
            or not isinstance(candidate["sysml_remove"], list)
            or not all(canonical_path(path) and safe_text(body) for path, body in candidate["files"].items())
            or not all(isinstance(path, str) and canonical_path(path) for path in candidate["sysml_remove"])):
        raise Invalid("submission needs plan text, a file-to-text map and a SysML removal list, with safe text and paths")
    return candidate


def protected(path, profile, guarded):
    if any(protect_paths.matches(p, path) for p in (*NEVER, *protect_paths.ALWAYS_PROTECTED, *guarded)):
        return True
    hooks = profile.get("hooks", {})
    allowed = (*BUILTIN_PROTECT_ALLOW, *hooks.get("protect_paths_allow", []))
    patterns = (*DEFAULT_PROTECT_PATHS, *hooks.get("protect_paths", ()))
    return (not any(protect_paths.matches(p, path) for p in allowed)
            and any(protect_paths.matches(p, path) for p in patterns))


def _fields(entry, fields):
    return all(isinstance(entry.get(key), str) and entry[key].strip() for key in fields)


def _new_spec_purposes(files, slug, tracked):
    prefix = f"openspec/changes/{slug}/"
    for path, body in files.items():
        relative = path.removeprefix(prefix)
        if (relative == path or not re.fullmatch(r"specs/[^/]+/spec[.]md", relative)
                or f"openspec/{relative}" in tracked):
            continue
        lines = body.splitlines()
        headings = [i for i, kind in enumerate(summary.scan(lines)) if kind == "heading"]
        purposes = [index for index, line_number in enumerate(headings) if lines[line_number] == "## Purpose"]
        if len(purposes) == 1:
            heading = purposes[0]
            start = headings[heading] + 1
            end = headings[heading + 1] if heading + 1 < len(headings) else len(lines)
            purpose = " ".join(" ".join(lines[start:end]).split())
            if len(purpose) >= 50:
                continue
        raise Invalid("a new OpenSpec capability needs a Purpose of at least 50 characters in its approved delta")


def validate(candidate, profile, binding, tracked, guarded):
    plan = candidate["plan"]
    lines = plan.splitlines()
    headings = [(i, line) for i, (line, kind) in enumerate(zip(lines, summary.scan(lines))) if kind == "heading"]
    manifest_rows = [i for i, line in headings if line == manifest.HEADING]
    if len(manifest_rows) != 1 or plan.count(manifest.HEADING) != 1:
        raise Invalid("include exactly one Implementation manifest heading")
    section = "\n".join(lines[manifest_rows[0] + 1:]).lstrip()
    if not section.startswith("```yaml\n"):
        raise Invalid("place the YAML manifest immediately under its heading")
    try:
        data = yaml.load(manifest.extract_manifest(plan), Loader=ManifestLoader)
        errors, warnings = manifest.validate(data, profile, plan_dir=profile["docs"]["plan_dir"].rstrip("/"),
                                           tracked=frozenset(tracked))
    except (yaml.YAMLError, TypeError, RecursionError, ValueError) as error:
        raise Invalid("manifest YAML is invalid") from error
    if errors:
        raise Invalid("\n".join(errors))
    if (not _fields(data, ("plan_slug", "feature_branch"))
            or not re.fullmatch(manifest.ID_RE, data["plan_slug"])
            or data["feature_branch"] != binding["branch"]):
        raise Invalid("use a kebab-case plan slug and the controller's intended feature branch")
    if "screenshots_after_merge" in data and not _fields(data, ("screenshots_after_merge",)):
        raise Invalid("screenshots_after_merge must be a command string")
    required_sections = ("Goal", "Current state", "Design", "Manual steps", "Risks and open questions")
    if profile["docs"].get("adr_dir"):
        required_sections += ("ADRs",)
    sections = {re.sub(r"^\d+\.\s*", "", heading[3:]): index
                for index, heading in headings}
    heading_positions = [index for index, _ in headings]
    for name in required_sections:
        start = sections.get(name)
        if start is None or start + 1 >= len(lines) or lines[start + 1].startswith("## "):
            raise Invalid(f"include a {name} section")
        end = next((i for i in heading_positions if i > start), len(lines))
        if not any(line.strip() for line in lines[start + 1:end]):
            raise Invalid(f"fill in the {name} section")

    acceptance = []
    paths = set()
    reserved = (*NEVER, *protect_paths.ALWAYS_PROTECTED, *guarded)
    for phase in data["phases"]:
        pid = phase["id"]
        deps = phase.get("depends_on", [])
        touches = phase.get("touches")
        if (not re.fullmatch(manifest.ID_RE, pid) or not _fields(phase, ("title", "brief"))
                or phase.get("complexity") not in ("S", "M") or not isinstance(deps, list)
                or not all(isinstance(dep, str) for dep in deps) or len(deps) != len(set(deps))
                or not touches or not all(isinstance(item, str) and item.strip() and not summary.is_placeholder(item)
                                         for item in phase["acceptance"])):
            raise Invalid(f"phase {pid} needs a brief, S/M sizing, valid dependencies, file scopes and acceptance text")
        if not re.search(r"^\s*1[.)]\s+\S", phase["brief"], re.MULTILINE):
            raise Invalid(f"phase {pid} brief needs numbered steps")
        if "worker_level_reason" in phase and not _fields(phase, ("worker_level_reason",)):
            raise Invalid(f"phase {pid} worker_level_reason must be text")
        if profile["docs"].get("index") and not phase["brief"].lstrip().startswith("Read first: "):
            raise Invalid(f"phase {pid} brief needs a Read first line")
        acceptance.extend(phase["acceptance"])
        for entry in touches:
            # Globs use the shared scope matcher; require a repository-relative static directory or file prefix.
            literal = manifest._static_prefix(entry).rstrip("/")
            parts = entry.removesuffix("/").split("/")
            if (entry != entry.strip() or not canonical_path(literal)
                    or any(part in ("", ".", "..") for part in parts)
                    or any(c in entry for c in ("\\", "\t", ":"))):
                raise Invalid(f"phase {pid} has a noncanonical scope")
            matched = {path for path in tracked if manifest.path_matches(path, entry)}
            matched.add(entry)
            if (any(protected(path, profile, guarded) for path in matched)
                    or any(manifest.paths_overlap(entry, path) for path in reserved)):
                raise Invalid(f"phase {pid} includes a protected path in its scope")
            paths.update(matched)
    if any("protected path" in warning for warning in warnings):
        raise Invalid("protected changes must be reported separately in the phase brief")
    problems, _ = summary.check(plan, "plan", changed=sorted(paths))
    if problems:
        raise Invalid("\n".join(problems))

    manual_ids = set()
    if "manual" in data and "manual_after" in data:
        raise Invalid("use only one of manual or manual_after")
    steps_start = sections["Manual steps"]
    steps_end = next((i for i in heading_positions if i > steps_start), len(lines))
    manual_text = "\n".join(lines[steps_start + 1:steps_end])
    for key in ("manual_before", "manual_after", "manual"):
        items = data.get(key, [])
        prefix = "mb" if key == "manual_before" else "ma"
        fields = ("id", "title", "why", "done_when") if prefix == "mb" else ("id", "title", "why")
        if not isinstance(items, list):
            raise Invalid(f"{key} must be a list")
        for item in items:
            if (not _fields(item, fields) or not re.fullmatch(prefix + r"[1-9][0-9]*-" + manifest.ID_RE, item["id"])
                    or item["id"] in manual_ids
                    or not re.search(r"(?<![\w-])" + re.escape(item["id"]) + r"(?![\w-])", manual_text)):
                raise Invalid(f"{key} needs unique IDs, typed fields and corresponding instructions in Manual steps")
            manual_ids.add(item["id"])

    for kind, field in (("spec", "spec_change"), ("sysml", "sysml_change")):
        expected = binding[kind]
        if (field in data) != expected or (expected and data[field] != data["plan_slug"]):
            raise Invalid(f"{field} must agree with the attended change classification and use the plan slug")
        if profile.get(kind) and not expected and any(manifest.paths_overlap(entry, pattern) for phase in data["phases"]
                                for entry in phase["touches"] for pattern in manifest.FENCES[field]["paths"]):
            raise Invalid(f"scope touches {kind} paths without a declared change")
    if binding["spec"]:
        _new_spec_purposes(candidate["files"], data["spec_change"], tracked)
    return data, acceptance


def seal(record, key):
    return {"record": record, "mac": hmac.digest(key, encode(record), "sha256").hex()}


def verify_seal(envelope, key):
    if not isinstance(envelope, dict) or set(envelope) != {"record", "mac"}:
        raise Invalid("approval envelope is invalid")
    record = envelope["record"]
    mac = envelope["mac"]
    if (not isinstance(record, dict) or not isinstance(mac, str) or not re.fullmatch(r"[a-f0-9]{64}", mac)
            or not hmac.compare_digest(mac, seal(record, key)["mac"])):
        raise Invalid("approval evidence is unauthenticated")
    return record


def known(record):
    """Reject a record version this tld does not know, or a `source` that does not fit its version."""
    version = record.get("version")
    if (isinstance(version, bool) or version not in SUPPORTED
            or (version == VERSION and "source" in record)
            or (version == PLAN_FILE_VERSION and record.get("source") != "plan-file")):
        raise Invalid(f"approval record version {version} is not supported (1, 2): "
                      "approval evidence is unauthenticated")


def authenticated(record, binding, now):
    known(record)
    if (record["decision"] != "approved" or record["binding"] != binding
            or not record["approved_at"] <= now < record["approved_at"] + APPROVAL_SECONDS
            or record["digest"] != digest(record["candidate"])):
        raise Invalid("approval is stale, expired or bound to different content or context")
    return record

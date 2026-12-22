"""The OpenCode asset set: owned paths, hashes, the builder and the agent permission lint."""

import hashlib
import json
import os
import re

import yaml

from tld.install import source

OWNED = re.compile(
    r"^(?:skills/tld-[a-z0-9]+(?:-[a-z0-9]+)*/(?:[a-z0-9_-][a-z0-9._-]*/)*[A-Za-z0-9_-][A-Za-z0-9._-]*\.md"
    r"|agents/tld-[a-z0-9]+(?:-[a-z0-9]+)*\.md"
    r"|commands/tld-[a-z0-9]+(?:-[a-z0-9]+)*\.md)\Z"
)
MANIFEST = "tld-assets.json"
PENDING = "tld-assets.pending.json"
LOCK = "tld-assets.lock"
CREATE_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
TEMP_SUFFIX = ".tld-tmp"
MANIFEST_SCHEMA = 1
TOP_DIRS = ("skills", "agents", "commands")
SINGULAR_DIRS = ("agent", "command", "skill")
ROOT_FILES = (MANIFEST, PENDING, LOCK)

ROLE_KINDS = {
    "architect": "review",
    "code-reviewer": "review",
    "security-reviewer": "review",
    "test-architect": "review",
    "ux-reviewer": "review",
    "dependency-auditor": "command",
    "reflektor": "command",
    "debugger": "edit",
    "refactorer": "edit",
    "tech-writer": "edit",
    "website-maintainer": "edit",
}
READ_ONLY_SHELL = (
    "pwd",
    "git --version",
    "git status --short --branch",
    "git rev-parse --show-toplevel",
    "git rev-parse HEAD",
    "git branch --show-current",
    "git worktree list",
    "git worktree list --porcelain",
    "git remote -v",
)
IMPLEMENTER = "implementer"
# Best-effort defense against accidents. Patterns match command text and are bypassable (command git, absolute paths, env, sh -c, aliases, interpreters, -C). Not a security boundary; the controller never relies on it.
IMPLEMENT_DENY = (
    "git commit *",
    "git push *",
    "git pull *",
    "git fetch *",
    "git stash *",
    "git checkout *",
    "git switch *",
    "git reset *",
    "git clean *",
    "git rebase *",
    "git merge *",
    "git branch *",
    "git tag *",
    "git config *",
    "git worktree *",
    "git restore *",
    "git remote *",
    "git update-ref *",
)
_ACTIONS = ("edit", "execute", "shell", "subagent", "websearch", "webfetch")
_EFFECTS = {
    "review": ("deny", "deny", "deny", "deny", "deny", "deny"),
    "command": ("deny", "ask", "ask", "deny", "deny", "deny"),
    "edit": ("ask", "ask", "ask", "deny", "deny", "deny"),
    "implement": ("allow", "allow", "allow", "deny", "deny", "deny"),
}
_CHECKLIST_LINK = re.compile(r"\.\./checklists/([A-Za-z0-9._-]+\.md)")


def hashes(files: dict[str, bytes]) -> dict[str, str]:
    return {path: hashlib.sha256(data).hexdigest() for path, data in files.items()}


def digest(hashes: dict[str, str]) -> str:
    text = "".join(f"{path}\t{hashes[path]}\n" for path in sorted(hashes))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def manifest(version: str, files: dict[str, bytes]) -> dict:
    h = hashes(files)
    return {"schema": MANIFEST_SCHEMA, "tool": "tld", "version": version, "digest": digest(h), "files": h}


def dump(obj: dict) -> bytes:
    return (json.dumps(obj, sort_keys=True, indent=2) + "\n").encode()


def temp_name(path: str) -> str:
    return path + TEMP_SUFFIX


def permissions(kind: str) -> list[dict]:
    entries = [
        {"action": a, "resource": "*", "effect": e} for a, e in zip(_ACTIONS, _EFFECTS[kind], strict=True)
    ]
    if kind == "review":
        entries += [{"action": "shell", "resource": cmd, "effect": "allow"} for cmd in READ_ONLY_SHELL]
    if kind == "implement":
        entries += [{"action": "shell", "resource": r, "effect": "deny"} for r in IMPLEMENT_DENY]
    return entries


def render_agent(role: str, card: str, checklists: dict[str, str], kind: str | None = None) -> str:
    if kind is None:
        kind = ROLE_KINDS[role]
    lines = card.splitlines()
    description = None
    for i, line in enumerate(lines):
        if line.startswith("# Role:"):
            description = next((x.strip() for x in lines[i + 1:] if x.strip()), None)
            break
    if not description:
        raise ValueError(f"role card '{role}' has no description line after its '# Role:' line")
    head = ["---", f"description: {json.dumps(description, ensure_ascii=False)}", "mode: primary", "permissions:"]
    for p in permissions(kind):
        head += [f"  - action: {p['action']}", f"    resource: {json.dumps(p['resource'])}", f"    effect: {p['effect']}"]
    head.append("---")
    text = "\n".join(head) + "\n" + card
    seen = []
    for name in _CHECKLIST_LINK.findall(card):
        if name not in seen:
            seen.append(name)
    for name in seen:
        if not text.endswith("\n"):
            text += "\n"
        text += f"\n## Appendix: checklists/{name}\n\n{checklists[name]}"
    return text.rstrip("\n") + "\n"


def _front_matter(text: str):
    lines = text.split("\n")
    if not lines or lines[0] != "---" or "---" not in lines[1:]:
        raise ValueError("no front matter")
    block = "\n".join(lines[1:lines.index("---", 1)])
    data = yaml.safe_load(block)
    if not isinstance(data, dict):
        raise ValueError("front matter is not a mapping")
    return data


def lint(files: dict[str, bytes]) -> list[str]:
    problems = []
    for path in sorted(files):
        if not OWNED.match(path):
            problems.append(f"{path}: not an owned path")
            continue
        try:
            text = files[path].decode("utf-8")
        except UnicodeDecodeError:
            problems.append(f"{path}: not UTF-8")
            continue
        if "\0" in text:
            problems.append(f"{path}: contains NUL")
            continue
        parts = path.split("/")
        agent = parts[0] == "agents"
        skill = parts[0] == "skills" and len(parts) == 3 and parts[2] == "SKILL.md"
        command = parts[0] == "commands"
        if not (agent or skill or command):
            continue
        try:
            fm = _front_matter(text)
        except (ValueError, yaml.YAMLError) as e:
            problems.append(f"{path}: bad front matter: {e}")
            continue
        if agent:
            problems += _lint_agent(path, fm)
        elif skill:
            if set(fm) != {"name", "description"}:
                problems.append(f"{path}: front matter keys must be name and description")
            elif fm["name"] != parts[1]:
                problems.append(f"{path}: skill name must be {parts[1]}")
        elif set(fm) != {"description"}:
            problems.append(f"{path}: front matter key must be description only")
    return problems


def _lint_agent(path: str, fm: dict) -> list[str]:
    problems = []
    role = path[len("agents/tld-"):-len(".md")]
    if set(fm) != {"description", "mode", "permissions"}:
        if "model" in fm:
            problems.append(f"{path}: agent names a model")
        problems.append(f"{path}: front matter keys must be description, mode and permissions")
    if fm.get("mode") != "primary":
        problems.append(f"{path}: mode must be primary")
    perms = fm.get("permissions")
    kind = "implement" if role == IMPLEMENTER else ROLE_KINDS.get(role)
    if kind is None:
        problems.append(f"{path}: unknown role {role}")
    elif perms != permissions(kind):
        problems.append(f"{path}: permissions differ from the {kind} template")
    for p in perms if isinstance(perms, list) else []:
        if kind != "implement" and isinstance(p, dict) and p.get("effect") == "allow" and "*" in str(p.get("resource")):
            problems.append(f"{path}: allow entry with a wildcard resource")
    return problems


def build() -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    for rel, data in source.read_tree("opencode").items():
        if rel.endswith(".skill.md") and "/" not in rel:
            name = rel[: -len(".skill.md")]
            files[f"skills/{name}/SKILL.md"] = data
        elif rel.endswith(".command.md") and "/" not in rel:
            name = rel[: -len(".command.md")]
            files[f"commands/{name}.md"] = data
        elif rel.endswith(".agent.md") and "/" not in rel:
            if rel != "tld-implementer.agent.md":
                raise ValueError(f"unknown asset source: {rel}")
            files["agents/tld-implementer.md"] = render_agent(
                IMPLEMENTER, data.decode("utf-8"), {}, kind="implement"
            ).encode("utf-8")
        else:
            raise ValueError(f"unknown asset source: {rel}")
    trees = {name: source.read_tree(name) for name in ("roles", "checklists", "stacks", "playbooks")}
    for name, tree in trees.items():
        for rel, data in tree.items():
            files[f"skills/tld-methodology/{name}/{rel}"] = data
    checklists = {rel: data.decode("utf-8") for rel, data in trees["checklists"].items()}
    for rel, data in trees["roles"].items():
        if "/" in rel:
            continue
        role = rel[: -len(".md")]
        if role not in ROLE_KINDS:
            raise ValueError(f"role card without a permission kind: {role}")
        files[f"agents/tld-{role}.md"] = render_agent(role, data.decode("utf-8"), checklists).encode("utf-8")
    problems = lint(files)
    if problems:
        raise ValueError("; ".join(problems))
    return dict(sorted(files.items()))

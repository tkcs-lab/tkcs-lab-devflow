"""Bounded authorization for an attended quick run using a pinned policy.

The caller supplies facts from its trusted controller, never from a tool payload.
Legacy session markers are neither created nor accepted by this authorization.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from tld.guard import no_force_push, no_git_tag, no_merge, protect_paths, secret_scan
from tld.guard._common import Ctx, guarded_workflows
from tld.guard.action import Action, Decision, Settings, allow, deny
from tld.guard.trust import Trusted

MAX_FILES = 8
MAX_LINES = 300
# A quick run cannot change policy, workflow execution or dependencies.
QUICK_EXCLUDED = (
    ".git", ".git/**", ".tld/**", ".github/workflows/**", ".opencode/**",
    "opencode.json", "opencode.jsonc", ".claude/**", ".mcp.json",
    "AGENTS.md", "CLAUDE.md", ".env*", "*.lock", "package-lock.json", "go.sum",
    "openspec/**", "sysml/**",
)


def canonical_path(path: str) -> bool:
    return (bool(path) and all(c.isprintable() for c in path)
            and not any(c in path for c in "\\:*?[]")
            and all(part not in ("", ".", "..") for part in path.split("/"))
            and not PurePosixPath(path).is_absolute())


@dataclass(frozen=True)
class Scope:
    project: str
    main: str
    base: str
    branch: str
    paths: frozenset[str]
    profile: dict

    def context(self, action: Action) -> Ctx:
        return Ctx(action, self.project, self.profile, settings=Settings(extra_protected=QUICK_EXCLUDED),
                   _trusted=Trusted(self.profile, True, self.main, self.base),
                   _trusted_resolved=(self.profile, True))

    def pre_action(self, action: Action) -> Decision:
        """Evaluate protection independent of the run's authorization."""
        if action.project_dir != self.project:
            return deny("action is outside the authorized repository")
        ctx = self.context(action)
        guards = (no_merge, no_force_push, no_git_tag, protect_paths, secret_scan)
        for guard in guards:
            reason = guard.evaluate(ctx)
            if reason:
                return deny(f"tld {guard.NAME}: {reason}")
        if action.kind == "write":
            path = Path(action.path or "")
            if not path.is_absolute():
                path = Path(action.cwd) / path
            root = Path(self.project)
            if not path.is_relative_to(root):
                return deny("write is outside the quick checkout")
            rel = path.relative_to(root).as_posix()
            if not canonical_path(rel) or path != path.resolve():
                return deny("quick writes require a canonical path without symlinks")
            if rel in guarded_workflows(ctx) or rel not in self.paths:
                return deny("write is outside the approved quick paths")
            if secret_scan.scan_text("\n".join(text for _, text in action.content), skip_marked=False):
                return deny("tld secret-scan: quick write contains credential-like text")
        return allow()


@dataclass(frozen=True)
class Grant:
    scope: Scope
    session: str
    issue: int
    expires: float

    def check(self, action: Action) -> Decision:
        decision = self.scope.pre_action(action)
        if decision.verdict != "allow":
            return decision
        if not self.issue or action.session_id != self.session or time.monotonic() >= self.expires:
            return deny("quick authorization is missing or expired for this session")
        if action.kind != "write":
            return deny("quick authorization permits only direct writes to approved paths")
        return allow()

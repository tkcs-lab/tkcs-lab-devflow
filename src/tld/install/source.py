"""Locate the tld content: the installed wheel layout or a source checkout."""

from pathlib import Path

import tld

CONTENT = {"roles": "roles", "checklists": "checklists", "stacks": "stacks", "playbooks": "playbooks", "opencode": "adapters/opencode/assets"}


class SourceError(Exception):
    """The requested content cannot be found."""


def _installed_root() -> Path:
    return Path(tld.__file__).resolve().parent / "content"


def _checkout_root() -> Path | None:
    root = Path(tld.__file__).resolve().parents[2]
    if (root / "pyproject.toml").is_file() and (root / "roles").is_dir():
        return root
    return None


def content_dir(name: str) -> Path:
    if name not in CONTENT:
        raise SourceError(f"unknown tld content '{name}'")
    installed = _installed_root() / name
    if installed.is_dir():
        return installed
    root = _checkout_root()
    if root is not None and (root / CONTENT[name]).is_dir():
        return root / CONTENT[name]
    raise SourceError(f"tld content '{name}' not found")


def read_tree(name: str) -> dict[str, bytes]:
    base = content_dir(name)
    files = {}
    for path in base.rglob("*"):
        rel = path.relative_to(base)
        if "__pycache__" in rel.parts or path.suffix != ".md" or path.is_symlink() or not path.is_file():
            continue
        files[rel.as_posix()] = path.read_bytes()
    return dict(sorted(files.items()))

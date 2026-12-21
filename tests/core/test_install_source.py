import subprocess
import tomllib

import pytest

from conftest import ROOT
from tld.install import source
from tld.install.source import CONTENT, SourceError, read_tree


def _ls(directory):
    out = subprocess.run(["git", "ls-files", directory], cwd=ROOT, check=True, capture_output=True, text=True).stdout
    return out.splitlines()


def test_install_source_checkout_trees():
    for name, directory in CONTENT.items():
        listed = _ls(directory)
        assert listed, directory
        assert all(f.endswith(".md") for f in listed), directory
        modes = subprocess.run(["git", "ls-files", "-s", directory], cwd=ROOT, check=True, capture_output=True, text=True).stdout
        assert "120000" not in [line.split()[0] for line in modes.splitlines()], directory
        expected = {f[len(directory) + 1:]: (ROOT / f).read_bytes() for f in listed}
        tree = read_tree(name)
        assert tree == expected
        assert list(tree) == sorted(tree)


def test_install_source_installed_layout_wins(tmp_path, monkeypatch):
    (tmp_path / "roles").mkdir()
    (tmp_path / "roles" / "x.md").write_bytes(b"x")
    (tmp_path / "roles" / "skip.txt").write_bytes(b"no")
    monkeypatch.setattr(source, "_installed_root", lambda: tmp_path)
    assert read_tree("roles") == {"x.md": b"x"}


def test_install_source_missing_content(tmp_path, monkeypatch):
    monkeypatch.setattr(source, "_installed_root", lambda: tmp_path)
    monkeypatch.setattr(source, "_checkout_root", lambda: None)
    with pytest.raises(SourceError) as err:
        read_tree("roles")
    assert str(err.value) == "tld content 'roles' not found"


def test_install_source_unknown_name():
    with pytest.raises(SourceError) as err:
        source.content_dir("nope")
    assert str(err.value) == "unknown tld content 'nope'"


def test_install_source_package_list():
    cfg = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["setuptools"]
    assert "packages" in cfg and isinstance(cfg["packages"], list)
    assert "find" not in cfg.get("packages", {}) if isinstance(cfg["packages"], dict) else True
    src = ROOT / "src"
    expected = {
        ".".join(p.parent.relative_to(src).parts) for p in (src / "tld").rglob("__init__.py")
    }
    expected |= {f"tld.content.{name}" for name in CONTENT}
    expected.add("tld.content.playbooks.policies")
    assert set(cfg["packages"]) == expected
    assert len(cfg["packages"]) == len(expected)
    mapping = cfg["package-dir"]
    for name, directory in CONTENT.items():
        assert mapping[f"tld.content.{name}"] == directory
    assert mapping["tld.content.playbooks.policies"] == "playbooks/policies"


def test_install_source_symlink_skipped(tmp_path, monkeypatch):
    (tmp_path / "roles").mkdir()
    (tmp_path / "outside.txt").write_bytes(b"secret")
    (tmp_path / "roles" / "ok.md").write_bytes(b"ok")
    (tmp_path / "roles" / "leak.md").symlink_to(tmp_path / "outside.txt")
    monkeypatch.setattr(source, "_installed_root", lambda: tmp_path)
    assert read_tree("roles") == {"ok.md": b"ok"}


def test_pyproject_build_requirement_is_bounded():
    import tomllib

    data = tomllib.loads((ROOT / "pyproject.toml").read_text())
    assert data["build-system"]["requires"] == ["setuptools>=84.2.1,<85"]


def test_pyproject_runtime_dependency_has_a_floor():
    import tomllib

    data = tomllib.loads((ROOT / "pyproject.toml").read_text())
    assert data["project"]["dependencies"] == ["PyYAML>=6.0.5"]

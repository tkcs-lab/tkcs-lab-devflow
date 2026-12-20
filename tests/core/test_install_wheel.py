import shutil
import subprocess
import sys
import tarfile
import zipfile

import pytest

from conftest import ROOT
from tld.install.source import CONTENT, read_tree

pytestmark = pytest.mark.slow


def _git(*args):
    return subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True).stdout


@pytest.fixture(scope="session")
def built_wheel(tmp_path_factory):
    base = tmp_path_factory.mktemp("wheel")
    tree = base / "tree"
    tree.mkdir()
    archive = base / "head.tar"
    archive.write_bytes(_git("archive", "HEAD"))
    with tarfile.open(archive) as tar:
        tar.extractall(tree, filter="data")
    # the working tree wins over HEAD, so uncommitted content and sources are built too
    for rel in _git("ls-files", "-z", "--cached", "--others", "--exclude-standard").decode().split("\0"):
        src = ROOT / rel
        if rel and src.is_file():
            (tree / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, tree / rel)
    out = base / "out"
    out.mkdir()
    subprocess.run(
        [sys.executable, "-m", "pip", "wheel", "--no-deps", "--no-build-isolation", "-w", str(out), str(tree)],
        check=True, capture_output=True,
    )
    wheels = list(out.glob("*.whl"))
    assert len(wheels) == 1
    return wheels[0]


def test_install_wheel_carries_content(built_wheel):
    with zipfile.ZipFile(built_wheel) as z:
        names = set(z.namelist())
        expected = {}
        for name in CONTENT:
            for rel, data in read_tree(name).items():
                expected[f"tld/content/{name}/{rel}"] = data
        prefix = "tld/content/"
        got = {
            n for n in names
            if n.startswith(prefix) and not n.endswith("/__init__.py") and not n.endswith(".pyc")
        }
        assert got == set(expected)
        assert any(n.startswith("tld/content/playbooks/policies/") for n in got)
        for n, data in expected.items():
            assert z.read(n) == data
        src = ROOT / "src"
        for pattern in ("schema/*.json", "templates/*", "board/web/*"):
            for f in (src / "tld").glob(pattern):
                if f.is_file():
                    assert f"tld/{f.relative_to(src / 'tld').as_posix()}" in names
        tracked = _git("ls-files", "src/tld").decode().split()
        for f in tracked:
            if f.endswith(".py"):
                assert f[len("src/"):] in names, f

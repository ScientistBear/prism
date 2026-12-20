"""Self-update against a throwaway 'GitHub' (a local bare repo): check, fast-forward, package installs
and rolling back when they fail."""

import subprocess

import pytest

from prism import updater


def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                          capture_output=True, text=True, check=True).stdout.strip()


@pytest.fixture
def repos(tmp_path, monkeypatch):
    origin, work, dev = tmp_path / "origin.git", tmp_path / "prism", tmp_path / "dev"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    subprocess.run(["git", "clone", "-q", str(origin), str(dev)], check=True, capture_output=True)
    (dev / "requirements.txt").write_text("fastapi\n")
    (dev / "app.py").write_text("v = 1\n")
    git(dev, "add", "-A")
    git(dev, "commit", "-qm", "first")
    git(dev, "push", "-q", "origin", "HEAD:main")
    subprocess.run(["git", "clone", "-q", str(origin), str(work)], check=True, capture_output=True)
    monkeypatch.setattr(updater, "ROOT", work)
    monkeypatch.setattr(updater, "state", {"checked": 0.0, "behind": 0, "changes": [], "error": "", "updating": "", "dirty": False, "ahead": 0})

    def publish(msg, files):
        for name, text in files.items():
            (dev / name).write_text(text)
        git(dev, "commit", "-qam", msg)
        git(dev, "push", "-q", "origin", "HEAD:main")
    return work, publish


def test_up_to_date(repos):
    st = updater._check()
    assert st["error"] == "" and st["behind"] == 0 and not st["dirty"]


def test_update_fast_forwards(repos, monkeypatch):
    work, publish = repos
    publish("Faster video", {"app.py": "v = 2\n"})
    publish("Fix a crash", {"app.py": "v = 3\n"})
    installs = []
    monkeypatch.setattr(updater, "_install_requirements", lambda: installs.append(1))
    st = updater._check()
    assert st["behind"] == 2 and st["changes"] == ["Fix a crash", "Faster video"]
    updater._apply()
    assert (work / "app.py").read_text(encoding="utf-8") == "v = 3\n" and updater.state["behind"] == 0
    assert not installs  # requirements.txt didn't change


def test_new_packages_installed_or_rolled_back(repos, monkeypatch):
    work, publish = repos
    publish("Needs a new package", {"requirements.txt": "fastapi\nnewpkg\n", "app.py": "v = 2\n"})
    updater._check()

    def fail():
        raise RuntimeError("installing the new Python packages failed: no newpkg")
    monkeypatch.setattr(updater, "_install_requirements", fail)
    with pytest.raises(RuntimeError, match="no newpkg"):
        updater._apply()
    assert (work / "app.py").read_text(encoding="utf-8") == "v = 1\n"  # still the version that works
    installs = []
    monkeypatch.setattr(updater, "_install_requirements", lambda: installs.append(1))
    updater._check()
    updater._apply()
    assert installs and (work / "app.py").read_text(encoding="utf-8") == "v = 2\n"


def test_never_overwrites_local_changes(repos):
    work, publish = repos
    publish("Upstream change", {"app.py": "v = 2\n"})
    (work / "app.py").write_text("v = 'mine'\n")
    st = updater._check()
    assert st["dirty"] and st["behind"] == 1
    with pytest.raises(RuntimeError, match="changes of its own"):
        updater._apply()
    assert (work / "app.py").read_text(encoding="utf-8") == "v = 'mine'\n"


def test_not_a_git_copy(tmp_path, monkeypatch):
    monkeypatch.setattr(updater, "ROOT", tmp_path)
    assert "wasn't downloaded with git" in updater.can_update()

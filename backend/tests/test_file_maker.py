"""Claude-made files: the script guard, running, installing what is missing, and who may download."""
import pytest

from app.services import file_maker as fm


@pytest.fixture(autouse=True)
def _files_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("FILES_DIR", str(tmp_path / "files"))


PPTX = """
from pptx import Presentation
p = Presentation()
s = p.slides.add_slide(p.slide_layouts[0])
s.shapes.title.text = "Sprint 4 ... Q&A / risks"
p.save("Sprint_4_Report.pptx")
"""


def test_makes_a_real_pptx_and_only_its_owner_can_get_it():
    files, installed = fm.make_files("a@x.com", PPTX)
    assert [f.name for f in files] == ["Sprint_4_Report.pptx"] and installed == []
    mine = fm.find_file("a@x.com", files[0].id)
    assert mine and mine.read_bytes()[:2] == b"PK"                      # a pptx is a zip
    assert fm.find_file("b@x.com", files[0].id) is None                  # somebody else's id gets nothing
    assert fm.find_file("a@x.com", files[0].id.replace("/", "/../")) is None


@pytest.mark.parametrize("code", [
    "import os\nprint(os.environ)", "import subprocess", "import socket", "open('/etc/passwd').read()", "x='../secret'",
    "exec('1')", "import requests", "from pathlib import Path\nPath.home()", "def (:",
])
def test_dangerous_scripts_never_run(code):
    with pytest.raises(fm.FileMakerError):
        fm.make_files("a@x.com", code)


def test_script_that_writes_nothing_or_crashes_says_so():
    with pytest.raises(fm.FileMakerError, match="wrote no file"):
        fm.make_files("a@x.com", "x = 1")
    with pytest.raises(fm.FileMakerError, match="ZeroDivisionError"):
        fm.make_files("a@x.com", "1/0")


def test_a_missing_library_is_installed_by_itself_then_the_script_runs_again(monkeypatch):
    calls = []

    def fake_install(packages, libs):
        calls.append(packages)
        (libs / "fakelib_xyz.py").write_text("VALUE = 'installed'\n")   # what pip would have put there

    monkeypatch.setattr(fm, "_pip_install", fake_install)
    files, installed = fm.make_files("a@x.com", "import fakelib_xyz\nopen('out.csv','w').write(fakelib_xyz.VALUE)")
    assert calls == [["fakelib-xyz"]] and installed == ["fakelib-xyz"]
    assert fm.find_file("a@x.com", files[0].id).read_text() == "installed"


def test_package_names_are_validated_and_run_limits_hold(monkeypatch):
    with pytest.raises(fm.FileMakerError):
        fm._pip_install(["x; rm -rf /"], fm.files_root())
    with pytest.raises(fm.FileMakerError):
        fm._pip_install(["git+https://evil.example/x"], fm.files_root())
    monkeypatch.setattr(fm, "RUN_TIMEOUT", 2)
    with pytest.raises(fm.FileMakerError, match="stopped"):
        fm.make_files("a@x.com", "while True:\n    pass")


def test_scripts_do_not_see_server_secrets(monkeypatch):
    monkeypatch.setenv("GIT_TOKEN", "super-secret-token-value")
    env = fm._clean_env(fm.files_root(), fm.files_root())
    assert "super-secret-token-value" not in " ".join(env.values()) and "GIT_TOKEN" not in env

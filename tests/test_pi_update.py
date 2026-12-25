"""scripts/pi-update.sh against a fake Pi: real pip and venv, stubbed system tools."""

import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "pi-update.sh"
SECRET = 'GRAFANA_KEY = "do-not-touch"\n'

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="bash script for the Pi")

STUBS = {
    "findmnt": "echo ${FAKE_FS:-overlay}",
    "mount": 'echo "mount $*" >>"$FAKE_LOG"',
    # The service "works" unless the installed package is marked broken.
    "systemctl": '[ "$1" != is-active ] || ! grep -q broken "$FAKE_PKG/__init__.py"',
    "journalctl": 'grep -q broken "$FAKE_PKG/__init__.py" || echo "Cycle t=1 connected=1"',
    "chown": "true",
    "sync": "true",
    # install -o U -g G -m MODE SRC DST, minus the ownership
    "install": 'while [ $# -gt 2 ]; do [ "$1" = -m ] && m=$2; shift; done; cp "$1" "$2"; chmod $m "$2"',
}


@pytest.fixture(scope="module")
def venv(tmp_path_factory):
    path = tmp_path_factory.mktemp("venv") / ".venv"
    subprocess.run([sys.executable, "-m", "venv", str(path)], check=True)
    return path


def _wheel(directory: Path, version: str, body: str) -> None:
    info = f"towerwatch-{version}.dist-info"
    with zipfile.ZipFile(directory / f"towerwatch-{version}-py3-none-any.whl", "w") as z:
        z.writestr("towerwatch/__init__.py", body)
        z.writestr(
            f"{info}/METADATA", f"Metadata-Version: 2.1\nName: towerwatch\nVersion: {version}\n"
        )
        z.writestr(
            f"{info}/WHEEL", "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
        )
        z.writestr(f"{info}/RECORD", "")


class FakePi:
    def __init__(self, tmp_path: Path, venv: Path):
        self.install = tmp_path / "opt"
        self.lower = tmp_path / "lower"
        self.log = tmp_path / "calls"
        self.log.touch()
        self.install.mkdir()
        shutil.copytree(venv, self.install / ".venv", symlinks=True)
        site = next((self.install / ".venv" / "lib").glob("python*/site-packages"))
        self.pkg = site / "towerwatch"
        self.pkg.mkdir()
        (self.pkg / "__init__.py").write_text("# old\n")
        (self.pkg / "credentials.py").write_text(SECRET)
        (self.pkg / "_version.txt").write_text("old1111 2026-04-25\n")
        info = site / "towerwatch-0.0.9.dist-info"
        info.mkdir()
        (info / "METADATA").write_text("Metadata-Version: 2.1\nName: towerwatch\nVersion: 0.0.9\n")
        files = ("towerwatch/__init__.py", f"{info.name}/METADATA", f"{info.name}/RECORD")
        (info / "RECORD").write_text("".join(f"{f},,\n" for f in files))
        self.sd_pkg = Path(f"{self.lower}{self.pkg}")
        shutil.copytree(site, self.sd_pkg.parent)
        self.stage = tmp_path / "stage"
        self.stage.mkdir()
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        for name, body in STUBS.items():
            (self.bin / name).write_text(f"#!/bin/bash\n{body}\n")
            (self.bin / name).chmod(0o755)

    def stage_update(self, body="# new\n", settings='CONNECTION_TYPE = "5g_cellular"\n'):
        for f in self.stage.iterdir():
            f.unlink()
        _wheel(self.stage, "0.1.0", body)
        (self.stage / "_version.txt").write_text("new2222 2026-12-25\n")
        (self.stage / "site.py").write_text(settings)

    def run(self, action: str, **env) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["bash", str(SCRIPT), "--on-pi", action, str(self.stage)],
            capture_output=True,
            text=True,
            timeout=60,
            env={
                **os.environ,
                "PATH": f"{self.bin}:{os.environ['PATH']}",
                "TW_INSTALL_DIR": str(self.install),
                "TW_LOWER": str(self.lower),
                "TW_CHECK_S": "1",
                "FAKE_PKG": str(self.pkg),
                "FAKE_LOG": str(self.log),
                **env,
            },
        )

    @staticmethod
    def version(pkg: Path) -> str:
        return (pkg / "_version.txt").read_text().split()[0]


@pytest.fixture
def pi(tmp_path, venv):
    return FakePi(tmp_path, venv)


def test_trial_updates_only_the_ram_layer_and_keeps_secrets(pi):
    pi.stage_update()
    result = pi.run("trial")

    assert result.returncode == 0, result.stderr
    assert pi.version(pi.pkg) == "new2222"
    assert (pi.pkg / "__init__.py").read_text() == "# new\n"
    creds = (pi.pkg / "credentials.py").read_text()
    assert creds.startswith(SECRET) and "5g_cellular" in creds
    assert (pi.pkg / "credentials.py").stat().st_mode & 0o777 == 0o640
    assert pi.version(pi.sd_pkg) == "old1111"
    assert (pi.sd_pkg / "credentials.py").read_text() == SECRET
    assert "do-not-touch" not in result.stdout + result.stderr


def test_second_trial_replaces_the_settings_block(pi):
    pi.stage_update()
    pi.run("trial")
    pi.stage_update(settings='CONNECTION_TYPE = "lte_cellular"\n')
    assert pi.run("trial").returncode == 0

    creds = (pi.pkg / "credentials.py").read_text()
    assert creds.count("CONNECTION_TYPE") == 1 and "lte_cellular" in creds


def test_version_that_does_not_run_is_rolled_back(pi):
    pi.stage_update(body="# broken\n")
    result = pi.run("trial")

    assert result.returncode != 0
    assert pi.version(pi.pkg) == "old1111"
    assert (pi.pkg / "credentials.py").read_text() == SECRET


def test_bad_settings_change_nothing(pi):
    pi.stage_update(settings="CONNECTION_TYPE = \n")
    assert pi.run("trial").returncode != 0
    assert pi.version(pi.pkg) == "old1111"


def test_keep_saves_to_the_sd_card_with_a_backup(pi):
    pi.stage_update()
    pi.run("trial")
    result = pi.run("keep")

    assert result.returncode == 0, result.stderr
    assert pi.version(pi.sd_pkg) == "new2222"
    assert (pi.sd_pkg / "credentials.py").read_text().startswith(SECRET)
    assert len(list(pi.sd_pkg.parent.glob("towerwatch-*.dist-info"))) == 1
    backups = list(Path(f"{pi.lower}{pi.install}").glob("backups/*-keep/towerwatch"))
    assert [pi.version(b) for b in backups] == ["old1111"]
    calls = pi.log.read_text().splitlines()
    assert calls == [f"mount -o remount,rw {pi.lower}", f"mount -o remount,ro {pi.lower}"]


def test_undo_restores_the_sd_card_version(pi):
    pi.stage_update()
    pi.run("trial")
    assert pi.run("undo").returncode == 0
    assert pi.version(pi.pkg) == "old1111"
    assert (pi.pkg / "credentials.py").read_text() == SECRET


def test_refuses_a_pi_without_an_overlay(pi):
    pi.stage_update()
    result = pi.run("trial", FAKE_FS="ext4")
    assert result.returncode != 0 and "deploy.sh" in result.stderr
    assert pi.version(pi.pkg) == "old1111"


def test_site_settings_limit_speed_test_data():
    """This link is metered: the default speed test moves about 140 MB a run."""
    path = SCRIPT.parent / "site-settings" / "standstill.py"
    settings: dict = {}
    exec(path.read_text(encoding="utf-8"), settings)
    per_run = (
        settings["CLOUDFLARE_THROUGHPUT_MAX_TOTAL_BYTES_OVERRIDE"]
        + settings["CLOUDFLARE_UPLOAD_MAX_TOTAL_BYTES_OVERRIDE"]
    )
    monthly = per_run * settings["CLOUDFLARE_THROUGHPUT_TESTS_PER_DAY_OVERRIDE"] * 30
    assert monthly <= 1_500_000_000

"""Build a portable Windows x64 folder and ZIP from the locked environment."""

from importlib.metadata import distributions
from pathlib import Path
import platform
import shutil
import subprocess
import sys

from s16trainer import __version__

ROOT = Path(__file__).resolve().parents[1]
APP = "S16SmartTrainer"
RUNTIME = {"bleak", "defusedxml", "fit-tool", "fitdecode", "pyside6-essentials",
           "qasync", "shiboken6", "typing-extensions", "pyinstaller"}


def copy_notices(destination: Path) -> None:
    for dist in distributions():
        name = dist.metadata["Name"].lower().replace("_", "-")
        if name not in RUNTIME and not name.startswith("winrt-"):
            continue
        for file in dist.files or ():
            parts = file.parts
            if not parts[0].endswith(".dist-info") or len(parts) < 2:
                continue
            if parts[1] == "licenses" or file.name.upper().startswith(("LICENSE", "COPYING", "NOTICE", "AUTHORS")):
                target = destination / name
                target.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(dist.locate_file(file), target / file.name)
    shutil.copyfile(Path(sys.base_prefix) / "LICENSE.txt", destination / "CPython-LICENSE.txt")


def package_release(release: Path) -> Path:
    # Qt links the Windows ICU ABI. PyInstaller can find incompatible ICU
    # DLLs belonging to other applications on the build host's PATH.
    internal = release / "_internal"
    for pattern in ("icu.dll", "icuuc.dll", "icuin.dll", "icudt*.dll"):
        for library in internal.glob(pattern):
            library.unlink()
    for pattern in ("*.md", "*.json"):
        for doc in (ROOT / "docs").glob(pattern):
            shutil.copyfile(doc, release / doc.name)
    shutil.copytree(ROOT / "examples", release / "examples", dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("simulation-recovery", "s16-sweet-spot-cues"))
    copy_notices(release / "licenses")
    shutil.copytree(ROOT / "docs" / "licenses", release / "licenses", dirs_exist_ok=True)
    return Path(shutil.make_archive(
        str(release.parent / f"{APP}-win-x64"), "zip", root_dir=release.parent, base_dir=APP))


def build() -> None:
    if sys.platform != "win32" or platform.machine().upper() not in ("AMD64", "X86_64"):
        raise SystemExit("This package is built on 64-bit x86 Windows.")
    dist = ROOT / "dist"
    dest = dist / __version__
    work = ROOT / "build"
    dest.mkdir(parents=True, exist_ok=True)
    work.mkdir(exist_ok=True)
    if (dist.resolve().parent != ROOT or dest.resolve().parent != dist.resolve()
            or (dest / APP).resolve().parent != dest.resolve()):
        raise SystemExit("Unexpected build output path.")
    command = [
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--windowed", "--onedir", "--noupx",
        "--name", APP, "--distpath", str(dest), "--workpath", str(work / "pyinstaller"),
        "--specpath", str(work), "--exclude-module", "garmin_fit_sdk", "--exclude-module", "pytest",
        "--add-data", f"{ROOT / 'examples' / 'quick-check.zwo'}:examples",
        "--add-data", f"{ROOT / 'examples' / 'sweet-spot-30.zwo'}:examples",
        "--add-data", f"{ROOT / 'examples' / 's16-sweet-spot-45.zwo'}:examples",
        "--add-data", f"{ROOT / 'examples' / 's16-sweet-spot-cues'}:examples/s16-sweet-spot-cues",
        str(ROOT / "trainer_app.py"),
    ]
    subprocess.run(command, cwd=ROOT, check=True)
    print(package_release(dest / APP))


if __name__ == "__main__":
    build()

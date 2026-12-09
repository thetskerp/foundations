"""Build and archive a native desktop release on Windows or macOS."""

from __future__ import annotations

import hashlib
import platform
import subprocess
import sys
import tomllib
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile


ROOT = Path(__file__).resolve().parents[1]
APP_NAME = "OIF-Foundations"


def build() -> Path:
    system = platform.system()
    if system not in {"Windows", "Darwin"}:
        raise SystemExit("Release builds are supported on Windows and macOS only")

    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    machine = platform.machine().lower()
    architecture = "arm64" if machine in {"arm64", "aarch64"} else "x64" if machine in {"amd64", "x86_64"} else machine
    system_name = "macos" if system == "Darwin" else "windows"
    release_dir = ROOT / "release"
    release_dir.mkdir(exist_ok=True)
    spec_dir = ROOT / "build" / "specs"
    spec_dir.mkdir(parents=True, exist_ok=True)
    archive_path = release_dir / f"{APP_NAME}-{version}-{system_name}-{architecture}.zip"

    command = [
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onedir",
        "--windowed", "--name", APP_NAME, "--collect-data", "oif",
        "--collect-data", "oif.standards", "--distpath", str(ROOT / "dist"),
        "--workpath", str(ROOT / "build" / "release"),
        "--specpath", str(spec_dir),
    ]
    if system == "Darwin":
        command.extend(["--osx-bundle-identifier", "ru.thetskerp.oif-foundations"])
    command.append(str(ROOT / "scripts" / "oif_desktop_entry.py"))
    subprocess.run(command, cwd=ROOT, check=True)

    if system == "Darwin":
        bundle = ROOT / "dist" / f"{APP_NAME}.app"
        executable = bundle / "Contents" / "MacOS" / APP_NAME
        if not executable.is_file():
            raise SystemExit(f"App executable was not created: {executable}")
        subprocess.run([
            "ditto", "-c", "-k", "--sequesterRsrc", "--keepParent",
            str(bundle), str(archive_path),
        ], check=True)
        expected_member = f"{APP_NAME}.app/Contents/MacOS/{APP_NAME}"
    else:
        bundle = ROOT / "dist" / APP_NAME
        executable = bundle / f"{APP_NAME}.exe"
        if not executable.is_file():
            raise SystemExit(f"Windows executable was not created: {executable}")
        with ZipFile(archive_path, "w", ZIP_DEFLATED, compresslevel=6) as archive:
            for path in sorted(bundle.rglob("*")):
                if path.is_file():
                    archive.write(path, path.relative_to(bundle.parent))
        expected_member = f"{APP_NAME}/{APP_NAME}.exe"

    with ZipFile(archive_path) as archive:
        members = archive.namelist()
        if expected_member not in members:
            raise SystemExit(f"Release archive is missing {expected_member}")
        if not any(member.endswith("oif/data/schemes/1.png") for member in members):
            raise SystemExit("Release archive is missing bundled scheme images")
        if not any(member.endswith("oif/data/geology/1.png") for member in members):
            raise SystemExit("Release archive is missing bundled geology images")

    digest = hashlib.sha256(archive_path.read_bytes()).hexdigest()
    checksum_path = archive_path.with_suffix(".sha256")
    checksum_path.write_text(f"{digest}  {archive_path.name}\n", encoding="ascii")
    print(f"Release: {archive_path}")
    print(f"SHA-256: {checksum_path}")
    return archive_path


if __name__ == "__main__":
    build()

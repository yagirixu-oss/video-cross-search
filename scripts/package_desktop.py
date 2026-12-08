"""ビルド済みアプリだけをZIP化し、SHA256と短い利用手順を添える。"""
import hashlib
import platform
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERSION = "1.0.0-dev"


def main():
    system = "windows" if sys.platform == "win32" else "macos"
    architecture = "arm64" if platform.machine().lower() in ("arm64", "aarch64") else "x64"
    name = f"VideoCrossSearch-{VERSION}-{system}-{architecture}"
    output = ROOT / "dist" / name
    output.mkdir(parents=True, exist_ok=True)
    source = ROOT / "dist" / ("VideoCrossSearch" if system == "windows" else "VideoCrossSearch.app")
    # symlinks=TrueはMacの.app内の実行ファイル・ライブラリー参照を保持する。
    shutil.copytree(source, output / source.name, symlinks=True, dirs_exist_ok=True)
    shutil.copyfile(ROOT / "docs/DESKTOP-GUIDE.md", output / "はじめに.md")
    shutil.copyfile(ROOT / "docs/DESKTOP-VALIDATION.md", output / "DESKTOP-VALIDATION.md")
    verification = output / "design/improvements-2026-12-08"
    verification.mkdir(parents=True, exist_ok=True)
    for document_name in ("VERIFICATION.md", "PIP-ADJUSTMENT.md"):
        shutil.copyfile(ROOT / "docs/design/improvements-2026-12-08" / document_name, verification / document_name)
    zip_path = ROOT / "dist" / (name + ".zip")
    if system == "macos":
        subprocess.run(["ditto", "-c", "-k", "--sequesterRsrc", "--keepParent", str(output), str(zip_path)], check=True)
    else:
        shutil.make_archive(str(zip_path.with_suffix("")), "zip", root_dir=output.parent, base_dir=output.name)
    checksum = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    zip_path.with_suffix(".sha256").write_text(checksum + "  " + zip_path.name + "\n", encoding="utf-8")
    print(zip_path.name, checksum)


if __name__ == "__main__":
    main()

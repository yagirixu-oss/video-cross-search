"""ビルド済みアプリだけをZIP化し、SHA256と短い利用手順を添える。"""
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERSION = "1.0.0-dev"


def main():
    system = "windows" if sys.platform == "win32" else "macos"
    architecture = "arm64" if platform.machine().lower() in ("arm64", "aarch64") else "x64"
    commit = os.environ.get("GITHUB_SHA", "")
    revision = "-" + commit[:7] if re.fullmatch(r"[0-9a-f]{40}", commit) else ""
    name = f"VideoCrossSearch-{VERSION}{revision}-{system}-{architecture}"
    source = ROOT / "dist" / ("VideoCrossSearch" if system == "windows" else "VideoCrossSearch.app")
    zip_path = ROOT / "dist" / (name + ".zip")
    # 毎回空の作業先へ組み立て、旧版の残ったファイルを配布ZIPへ混ぜない。
    with tempfile.TemporaryDirectory(prefix="package-", dir=ROOT / "dist") as staging:
        if not Path(staging).resolve().is_relative_to((ROOT / "dist").resolve()):
            raise RuntimeError("配布作業先がビルド出力の外にあります。")
        output = Path(staging) / name
        output.mkdir()
        # symlinks=TrueはMacの.app内の参照を保持する。
        shutil.copytree(source, output / source.name, symlinks=True)
        shutil.copyfile(ROOT / "docs/DESKTOP-GUIDE.md", output / "はじめに.md")
        shutil.copyfile(ROOT / "docs/DESKTOP-VALIDATION.md", output / "DESKTOP-VALIDATION.md")
        for design, names in (("improvements-2026-12-08", ("VERIFICATION.md", "PIP-ADJUSTMENT.md")),
                              ("home-quota-2026-12-08", ("VERIFICATION.md",))):
            verification = output / "design" / design
            verification.mkdir(parents=True)
            for document_name in names:
                shutil.copyfile(ROOT / "docs/design" / design / document_name, verification / document_name)
        (output / "BUILD-INFO.json").write_text(json.dumps({"version": VERSION, "commit": commit or None,
            "platform": system, "architecture": architecture}, indent=2), encoding="utf-8")
        if system == "macos":
            subprocess.run(["ditto", "-c", "-k", "--sequesterRsrc", "--keepParent", str(output), str(zip_path)], check=True)
        else:
            shutil.make_archive(str(zip_path.with_suffix("")), "zip", root_dir=output.parent, base_dir=output.name)
    checksum = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    zip_path.with_suffix(".sha256").write_text(checksum + "  " + zip_path.name + "\n", encoding="utf-8")
    print(zip_path.name, checksum)


if __name__ == "__main__":
    main()

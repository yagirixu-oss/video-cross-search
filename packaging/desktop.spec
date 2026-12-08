"""OSごとに実行する。個人データを含めず、画面と固定カタログだけを同梱。"""
import sys
from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files, copy_metadata

root = Path(SPECPATH).parent
datas = [
    (str(root / "backend/static"), "backend/static"),
    (str(root / "backend/data/videos.json"), "backend/data"),
]
datas += [(str(root / "frontend" / name), "frontend") for name in ("index.html", "app.js", "history.js", "styles.css")]
datas += [(str(path), "frontend/desktop") for path in (root / "frontend/desktop").iterdir() if path.suffix in (".html", ".css", ".js")]
datas += collect_data_files("certifi") + collect_data_files("tzdata")
datas += copy_metadata("keyring", recursive=True)
hidden = ["uvicorn.logging", "uvicorn.loops.auto", "uvicorn.protocols.http.auto",
          "uvicorn.protocols.http.h11_impl", "uvicorn.protocols.websockets.auto", "uvicorn.lifespan.on"]
hidden += ["keyring.backends.Windows"] if sys.platform == "win32" else ["keyring.backends.macOS"]
analysis = Analysis([str(root / "backend/desktop_entry.py")], pathex=[str(root / "backend")],
                    binaries=[], datas=datas, hiddenimports=hidden,
                    excludes=["pytest", "tkinter", "unittest"], noarchive=False)
pyz = PYZ(analysis.pure)
executable = EXE(pyz, analysis.scripts, [], exclude_binaries=True, name="VideoCrossSearch",
                 debug=False, strip=False, upx=False, console=False, disable_windowed_traceback=True,
                 codesign_identity=None, entitlements_file=None)
collection = COLLECT(executable, analysis.binaries, analysis.datas, strip=False, upx=False, name="VideoCrossSearch")
if sys.platform == "darwin":
    application = BUNDLE(collection, name="VideoCrossSearch.app", bundle_identifier="jp.yagirixu.video-cross-search",
                         info_plist={"CFBundleShortVersionString": "1.0.0", "CFBundleVersion": "1",
                                     "LSMinimumSystemVersion": "15.0", "LSUIElement": True})

"""アプリ本体の差し替えで個人データが消えない保存先を決める。"""
import ctypes
import os
import sys
from dataclasses import dataclass
from pathlib import Path


def protect_directory(path: Path) -> None:
    """新しい保存領域を本人だけが読み書きできる状態にする。失敗は隠さない。"""
    path.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        path.chmod(0o700)
        return
    descriptor = ctypes.c_void_p()
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    convert = advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW
    convert.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32,
                        ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p]
    convert.restype = ctypes.c_int
    # OWはこのフォルダーの所有者。子ファイルにも同じアクセス範囲を継承する。
    if not convert("D:P(A;OICI;FA;;;OW)", 1, ctypes.byref(descriptor), None):
        raise OSError(ctypes.get_last_error(), "保存先のアクセス権を準備できません。")
    try:
        apply = advapi.SetFileSecurityW
        apply.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_void_p]
        apply.restype = ctypes.c_int
        if not apply(str(path), 0x80000004, descriptor):
            raise OSError(ctypes.get_last_error(), "保存先のアクセス権を設定できません。")
    finally:
        free = ctypes.WinDLL("kernel32").LocalFree
        free.argtypes = [ctypes.c_void_p]
        free(descriptor)


@dataclass(frozen=True)
class AppPaths:
    """保存領域と配布物の領域を明確に区別する。"""
    data: Path
    resources: Path

    @classmethod
    def discover(cls, data: Path | None = None):
        if data is None:
            if sys.platform == "win32":
                local = os.environ.get("LOCALAPPDATA")
                if not local:
                    raise RuntimeError("Windowsの個人データ保存先を確認できません。")
                data = Path(local) / "VideoCrossSearch"
            elif sys.platform == "darwin":
                data = Path.home() / "Library" / "Application Support" / "VideoCrossSearch"
            else:
                raise RuntimeError("この配布版の対象はWindowsとMacです。")
        resources = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[2]))
        return cls(data.resolve(), resources.resolve())

    @property
    def database(self):
        return self.data / "app.sqlite3"

    @property
    def backup(self):
        return self.data / "migration-backup.sqlite3"

    def prepare(self):
        protect_directory(self.data)


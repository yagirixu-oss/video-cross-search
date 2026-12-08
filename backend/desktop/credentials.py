"""利用者のAPIキーを、OSの資格情報ストアにだけ保存する。"""
import sys

SERVICE = "VideoCrossSearch.YouTube"
ACCOUNT = "api-key"


class CredentialError(RuntimeError):
    """キーそのものを含まない利用者向けの保存エラー。"""


class CredentialStore:
    """許可したOSバックエンドを直接選び、平文バックエンドへの代替を防ぐ。"""

    def __init__(self, backend=None):
        if backend is None:
            try:
                if sys.platform == "win32":
                    from keyring.backends.Windows import WinVaultKeyring
                    backend = WinVaultKeyring()
                elif sys.platform == "darwin":
                    from keyring.backends.macOS import Keyring
                    backend = Keyring()
                else:
                    raise CredentialError("WindowsまたはMacの資格情報ストアが必要です。")
            except ImportError:
                raise CredentialError("キー保存用の部品がありません。配布ファイルを確認してください。") from None
        self.backend = backend

    def get(self):
        try:
            return self.backend.get_password(SERVICE, ACCOUNT) or ""
        except Exception:
            raise CredentialError("保存したAPIキーを読み出せません。OSの許可を確認してください。") from None

    def set(self, value):
        try:
            self.backend.set_password(SERVICE, ACCOUNT, value)
        except Exception:
            raise CredentialError("APIキーを保存できませんでした。元の設定は変更していません。") from None

    def delete(self):
        if not self.get():
            return
        try:
            self.backend.delete_password(SERVICE, ACCOUNT)
        except Exception:
            raise CredentialError("APIキーを削除できませんでした。OSの許可を確認してください。") from None


# 現在のアプリを開発する

ソースを変更する人向けの手順です。通常利用は [配布ZIP](SHARING.md) を使います。
開発・配布用の基準はPython **3.13.13**、依存関係は `backend/requirements-desktop.lock` です。

## Windowsで初回準備

リポジトリをcloneするか、GitHubの「Code → Download ZIP」を展開します。
以下はルートの `README.md` があるフォルダーでPowerShellを開いて実行します。

```powershell
py -3.13 -m venv .venv-desktop
.\.venv-desktop\Scripts\python.exe -m pip install -r backend/requirements-desktop.lock
```

Python 3.13が見つからない場合は先にインストールします。仮想環境は別のPCや別のフォルダーからコピーせず、その場所で作成します。

## 開発中の起動

```powershell
cd backend
..\.venv-desktop\Scripts\python.exe -m desktop.launcher --data-dir ..\.test-data\development
```

ブラウザーが自動で開きます。2回目も同じ起動コマンドを使います。
変更を反映するときは「設定 → アプリを終了」で停止してから再起動してください。
開発用のデータ保存先を明示して、普段使う配布版の履歴DBと分けています。
同時起動で8000番が使用中の場合は、空いているポートを自動で選びます。

APIキーは画面の設定から登録します。`--data-dir` はDB等の保存先を分ける指定であり、OSの資格情報ストアのキーは同じOSユーザーで共通です。
検証のためにキーを変更・削除すると普段使う設定にも影響します。

現在の画面は `frontend/desktop/` です。[画面の構成](../frontend/README.md) と [配布版API](DESKTOP-API.md) を参照してください。
HTMLの直接起動やLive Server、`uvicorn app.main:app` は現在のアプリの起動手順ではありません。

## 自動確認

リポジトリのルートから始め、Pythonの確認だけ `backend` へ移動して実行します。JavaScriptの確認にはNode.jsが必要です。通常利用や画面のビルドには不要です。

```powershell
$env:PYTHONUTF8 = "1"
$env:PYTEST_DISABLE_PLUGIN_AUTOLOAD = "1"
cd backend
..\.venv-desktop\Scripts\python.exe -m pytest tests -q
cd ..
node --test frontend/tests/playback.test.js frontend/tests/home-focus.test.js frontend/tests/player-frame.test.js frontend/tests/usage.test.js frontend/tests/home-feed.test.js
```

実際の動画・ブラウザーの確認は自動テストとは別です。[検証記録](DESKTOP-VALIDATION.md) で区別します。
Macでの開発も同じPythonとロックファイルを使い、仮想環境の実行パスは `.venv-desktop/bin/python` に置き換えます。

## Windows配布物の生成

ルートから実行します。利用中のアプリは別の固定フォルダーへ置き、ビルドの `dist` から普段使いのアプリを起動しないでください。

```powershell
.\.venv-desktop\Scripts\python.exe -m PyInstaller --noconfirm packaging/desktop.spec
.\.venv-desktop\Scripts\python.exe scripts/smoke_desktop.py dist/VideoCrossSearch/VideoCrossSearch.exe
.\.venv-desktop\Scripts\python.exe scripts/package_desktop.py
```

`dist/VideoCrossSearch` はビルド出力、ZIPと `.sha256` は共有用です。古い配布ZIPは現行配布物と別の保管先へ移します。
GitHubでは [Desktop packages](https://github.com/yagirixu-oss/video-cross-search/actions/workflows/desktop.yml) がOSごとにビルド・テスト・配布物生成を行います。

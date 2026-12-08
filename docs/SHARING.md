# アプリの取得・共有手順

チームメンバーには [リポジトリのREADME](../README.md) と、この手順を共有してください。
APIキーは **利用者それぞれが用意して、アプリの設定画面へ登録** します。

## 配布ZIPを取得する

1. [Desktop packages](https://github.com/yagirixu-oss/video-cross-search/actions/workflows/desktop.yml) を開きます。
2. `main` の実行で、3つのOS別ビルドがすべて成功しているものを開きます。実行中・失敗の回は選びません。
3. ページ下部の **Artifacts** から、自分のOSに合う項目を選びます。

| 利用環境 | Artifactsの名前 | 起動ファイル |
| --- | --- | --- |
| Windows 11 x64 | `VideoCrossSearch-windows-x64` | `VideoCrossSearch.exe` |
| MacのIntel CPU | `VideoCrossSearch-macos-x64` | `VideoCrossSearch.app` |
| MacのAppleシリコン（M1・M2等） | `VideoCrossSearch-macos-arm64` | `VideoCrossSearch.app` |

ArtifactsのダウンロードにはGitHubへのサインインが必要です。
ダウンロードしたZIPを展開すると、アプリの配布ZIPと `.sha256` が入っています。
**中にある配布ZIPも展開** し、同梱の「はじめに.md」に沿って起動します。
Windowsのexeだけを取り出さず、`_internal` を含む `VideoCrossSearch` フォルダーを一緒に保持してください。

2026年12月8日に確認したアプリの基準は **2253bcd** です。
[この版の成功したビルド](https://github.com/yagirixu-oss/video-cross-search/actions/runs/48010856449) でWindows・Mac Intel・Mac Appleシリコンの配布物を確認しました。
Artifactsの保管は14日間です。期限切れの場合は、その後の成功した実行から取得してください。
実機で確認した範囲は [検証記録](DESKTOP-VALIDATION.md) を参照してください。

## 初回と普段の起動

初回は配布物を毎回変わるDownloads内ではなく、継続して使う場所へ置きます。
Windowsなら `%LOCALAPPDATA%\Programs\VideoCrossSearch` にexeと `_internal` を置き、exeのショートカットをデスクトップへ作ると起動場所が一つになります。
Macなら `VideoCrossSearch.app` をアプリケーションフォルダーへ置きます。

2回目からは、そのショートカットまたはアプリを開くだけです。
初回設定・操作・終了・更新は [配布版の使い方](DESKTOP-GUIDE.md) にまとめています。

## ZIPを直接チームへ渡す場合

ビルドから取得した配布ZIPと `.sha256` をそのまま渡します。
利用中のデータフォルダー、APIキー、Takeoutファイル、古いソース一式は含めません。
配布物は個人データを含まない構成で生成されます。

GitHubの「Code → Download ZIP」は開発用ソースであり、上のアプリ配布ZIPとは別です。
コードを変更するメンバーは [開発手順](DEVELOPMENT.md) を使ってください。
GitHubのURL自体はアプリの公開サーバーではありません。各自のPCで起動して利用します。

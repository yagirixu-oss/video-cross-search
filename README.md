# Video Cross Search

YouTubeとニコニコ動画を、ひとつの画面で検索・再生する授業制作のアプリです。
現在の利用対象は **アプリ配布版 1.0.0-dev** です。起動用ファイルを開くとブラウザーに画面が表示されます。

## アプリを使う

1. [配布ファイルの取得・共有手順](docs/SHARING.md) から、自分のOSに合った配布ZIPを取得します。
2. ZIPをすべて展開し、Windowsは `VideoCrossSearch.exe`、Macは `VideoCrossSearch.app` を開きます。
3. YouTubeを使う人は、各自のAPIキーをアプリの設定画面へ登録します。PythonやLive Serverは不要です。

**GitHubの「Code → Download ZIP」は開発用ソースです。通常利用には、上の手順のOS別アプリを使ってください。**

- [使い方・更新・保存先](docs/DESKTOP-GUIDE.md)
- [チームへの共有手順](docs/SHARING.md)
- [現在の検証結果](docs/DESKTOP-VALIDATION.md)
- [開発環境の準備](docs/DEVELOPMENT.md)
- [資料一覧とフォルダー構成](docs/README.md)

## 現在の機能

- YouTube・ニコニコの横断検索、対象サイト・並び順・期間・ジャンル・YouTubeの動画種別による絞り込み。
- 続きからの追加検索。条件に合う候補を補充し、1回に合計12本の表示を目指します。
- 日本の人気チャートとニコニコの直近30日上位から、候補を一巡するまで未表示の動画を優先して入れ替え。
- YouTube検索の残量目安と日次更新時刻を表示し、制限中は対象サイトへの新規検索を停止。
- 「人気動画からピックアップ」と「あなたへのおすすめ」を別々の段に表示するホーム。
- アプリ内再生、元サイトでの再生、Chrome・Edge向けの小窓再生（PiP）。
- サムネイル・タイトルのクリック時の動作を設定可能。初期値はアプリ内再生です。
- ハートの「いいね」、ブックマークの「保存」、その他の操作をまとめた「…」メニュー。
- 視聴・開封履歴、Takeoutの履歴取り込み、履歴に基づく検索補正。

YouTubeの通常動画・ショートの区分は推定です。元サイトの推薦や視聴履歴と自動同期するものではありません。
履歴・いいね・保存・設定は利用者のPCへ保存し、APIキーはOSの資格情報ストアへ保存します。

## 開発と検証の状態

Python / FastAPI と HTML / CSS / JavaScriptで実装し、PyInstallerでアプリを配布しています。
Windows Chromeで主要な画面操作・実動画再生を確認済みです。Macはビルドと起動等の自動確認までで、実機操作は未確認です。
Edgeの実操作を含む残る確認は [検証記録](docs/DESKTOP-VALIDATION.md) にまとめています。

現行の起動入口は `backend/desktop/launcher.py`、画面は `frontend/desktop/` です。
旧Web試作版の手順は [過去資料](docs/archive/web-prototype/README.md) にまとめました。

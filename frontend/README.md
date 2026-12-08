# 現在の画面の構成

アプリ配布版の編集先は **`frontend/desktop/`** です。
起動は [開発手順](../docs/DEVELOPMENT.md) の `python -m desktop.launcher` を使います。
認証を含むAPIと同じサーバーから表示するため、HTMLの直接起動やLive Serverは使いません。

| ファイル | 役割 |
| --- | --- |
| `desktop/index.html` | ホーム、検索、設定、履歴等の画面 |
| `desktop/desktop.css` | 現在の画面・カード・アイコンのスタイル |
| `desktop/main.js` | 画面の切替、検索、設定、履歴等の連携 |
| `desktop/api.js` | 起動セッションとAPI通信 |
| `desktop/cards.js` | 動画カード、いいね・保存、その他メニュー |
| `desktop/home-feed.js`、`desktop/home-focus.js` | 人気・おすすめの段、追加表示の保持 |
| `desktop/player.js`、`desktop/player-adapter.js` | 再生パネル・PiP・動画プレーヤーの制御 |
| `desktop/player-frame.*` | ニコニコのプレーヤー専用ページ |
| `tests/` | 履歴の10秒条件、ホームの保持、プレーヤー連携のテスト |

直下の `index.html`、`app.js`、`history.js`、`styles.css` は旧Web試作版の画面です。
共通処理・互換性確認のため残していますが、現在の画面の変更先と取り違えないでください。

- [現在のAPI](../docs/DESKTOP-API.md)
- [現在の使い方](../docs/DESKTOP-GUIDE.md)
- [旧画面の仕様・実装説明](../docs/archive/web-prototype/FRONTEND.md)

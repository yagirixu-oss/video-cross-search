# アプリ配布版の検証記録

対象：1.0.0-dev／2026年12月8日。承認済み仕様に沿った実装の記録であり、全項目の合格宣言ではない。
旧版の記録は [VALIDATION.md](VALIDATION.md) を参照する。

## 実施済み

- Python 3.13.13上でバックエンド173件成功。既存149件に、配布版・ジャンル・いいね・保存・ホーム候補・利用数・期限・移行・キャンセル境界の検証を追加。TestClientのhttpx移行予告警告1件が残る。
- 10秒判定のJavaScriptテスト9件成功。停止、バッファ待ち、シーク、非表示、スリープ復帰を加算せず、倍速でも実経過時間を超えない。
- 独立したデータ保存先で、初回設定、ニコニコの人気ホーム12本、検索語「太鼓の達人」＋ゲーム＋ニコニコ、いいねと保存、片側解除、再読み込み後の保持をブラウザー操作で確認。
- 元サイトリンクのCtrlクリックで開封履歴が1件増え、「再生は未確認」と表示されることを確認。
- テスト用の履歴・保存で個人向けホームへ切り替わり、関連投稿者・話題の理由表示、「さらに表示」で24本になることを確認。
- ニコニコ公式検索APIの複数contentIdフィルターを公開動画2件で確認。保存一覧の期限切れ更新は1ページ内をまとめて照会する。
- Windowsの資格情報ストアで、専用サービス名とダミー値による保存・読出・削除が成功。実際の利用者キーを移動・複製していない。
- Windows実行ファイルをPyInstaller 6.22.3で生成。単体プロセスの起動、セッション保護、HTML/JS配信、二重起動抑止、設定の再起動後保持、明示終了を専用一時データで確認。
- Windows配布物の画面で、保存した履歴・好みの保持、APIキー未設定時の案内、連続更新の待機、「新しい順」での結果変更、「もっと見る」で3本から7本への追加、設定画面からの終了を確認。
- GitHub mainの45d84a3と作業前のソース控えが一致。他の更新を上書きする差分は検出していない。

## OS別ビルドの結果

[GitHub Actions実行記録](https://github.com/yagirixu-oss/video-cross-search/actions/runs/47974589708)（ff89e31）で次を確認した。

| 環境 | 自動テスト | 配布物生成 | 起動・二重起動・再起動・終了 |
| --- | --- | --- | --- |
| Windows x64 / windows-2025 | 成功 | 成功 | 成功 |
| Mac Intel / macos-15-intel | 成功 | 成功 | 成功 |
| Mac Appleシリコン / macos-15 | 成功 | 成功 | 成功 |

各OSのZIPとSHA256がArtifactsに保存された。保持期間は14日。MacでGUIの初回許可や再生を確認した結果ではない。
最終見直しでは、ホームへコピーした候補が元の情報期限を延ばさない検証を追加。変更部分の24件、続いて上記CIで全173件とJavaScript9件が成功した。

## ニコニコの埋め込み再生エラー修正（2026年12月8日）

前回失敗した `sm9` と `sm12437294` を、独立した検証データのアプリで再確認した。
原因の切り分けには、同じ調査用ブラウザーと動画を使い、アプリから独立した最小のiframeページでも比較した。

| 条件 | 結果 |
| --- | --- |
| 修正前のアプリ：127.0.0.1の参照元を送信 | sm9は再生開始後にエラー。0秒のまま |
| 最小ページ：strict-origin-when-cross-origin | 同じエラーを再現 |
| 最小ページ：no-referrer | sm9の映像・再生時間の進行を確認（6.25秒、paused=false、readyState=4） |
| 最小ページを元の参照元設定へ戻す | 再び同じエラーを再現 |
| 修正後のアプリ：ニコニコのiframeだけno-referrer | sm9は3.75秒→15.66秒、sm12437294は5.15秒まで進行。どちらも映像とコメントの表示を確認 |

修正は `frontend/desktop/player.js` のニコニコ用iframeに `referrerPolicy = "no-referrer"` を指定するもの。
参照元の送信条件と失敗の関係は比較実験で確認した。提供元内部でどの判定が拒否しているか、応答のHTTPステータスまでは確認していない。
ブラウザーはH.264・AACのcanPlayTypeがprobably、MediaSource対応がtrueだったため、今回の失敗を単純な形式未対応とは扱わない。
ページ全体・YouTubeの参照元ポリシー、セッション保護、公式プレーヤーの動画取得方法は変更していない。
iframe単位の指定は既存のHTML標準機能であり、独自の動画取得方式を追加したものではない。

再生後に「閉じる」でiframeが0個になることを確認。ニコニコを15秒以上再生しただけでは履歴0件のまま、「見たと記録」で1件へ増えた。
元サイトを直接開く操作は調査用ブラウザーのサイト制限で実施できなかったが、アプリ内の公式埋め込みでは上記を確認できた。
全動画、全ブラウザー、Macでの実再生、音声出力の聴取まで確認した結果ではない。

参照：[iframeのreferrerpolicy](https://developer.mozilla.org/en-US/docs/Web/HTML/Reference/Elements/iframe#referrerpolicy)、[canPlayType](https://developer.mozilla.org/en-US/docs/Web/API/HTMLMediaElement/canPlayType)。

## 未完了・実機確認が必要なこと

- Mac Intel/AppleシリコンのCIでのビルド・プロセス起動は成功。ダウンロード後の初回起動許可、Keychain、Safari・Chromeの実操作は、Macがないため未実施。
- ニコニコの既知の2本の再生エラーは上記の修正で解消。Macやほかのブラウザーでの実操作、個別の埋め込み不可動画は引き続き確認対象。
- YouTube実キーでの配布版の接続・埋め込み再生・10秒記録の通し確認。模擬APIと時間計算の合格とは区別する。
- WindowsのクリーンPCでの初回ダウンロード警告・既定ブラウザーの自動表示、異なるOSユーザーとの実機分離。
- 3人による推薦内容の評価、手順書だけでの初回操作。テストデータで順位が変わることと、本人に有用であることは別。
- 個人キー方式とAPIデータ保持・加工の提供元条件への適合。[成立条件の調査](design/FEASIBILITY.md)に未解決事項を残している。

## 再現するコマンド

プロジェクトルートでPython 3.13.13環境を用意し、`python -m pip install -r backend/requirements-desktop.lock`。

```text
cd backend
python -m pytest tests -q
cd ..
node --test frontend/tests/playback.test.js
python -m PyInstaller --noconfirm packaging/desktop.spec
python scripts/smoke_desktop.py dist/VideoCrossSearch/VideoCrossSearch.exe
python scripts/package_desktop.py
```

Macの起動確認対象は `dist/VideoCrossSearch.app/Contents/MacOS/VideoCrossSearch`。
スモーク確認は一時フォルダー、テストは隔離DB・模擬APIを使う。実キーをCIへ渡さない。

## 実装上の決定

既存技術：FastAPI、SQLite、公式API・埋め込み、keyring、PyInstaller、GitHub Actions。
本アプリ向けの設計値：推薦の重み、候補の組み合わせ、6時間更新・60秒待機・1日20要求。
推薦品質の実証や新発明を主張するものではない。

動画情報の再確認にはYouTube videos.listとニコニコのIDフィルターを使い、削除・非公開・通信失敗を取得成功とみなさない。
古い情報を履歴へコピーしても元の期限を延長しない。スキーマ2への移行は元DBの整合したコピーを作り、トランザクションで更新する。
配布の入口は専用ランチャー、旧版の `uvicorn app.main:app` は既存試作用として保持している。

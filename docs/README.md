# 資料の入口

現在の対象はアプリ配布版 **1.0.0-dev** です。通常利用、開発、過去資料の入口をここにまとめています。

| やりたいこと | 読む資料 |
| --- | --- |
| ダウンロードして使う／チームへ渡す | [取得・共有手順](SHARING.md) |
| 操作・初回設定・更新・保存先を確認する | [配布版の使い方](DESKTOP-GUIDE.md) |
| 何が検証済みか確認する | [現在の検証状況](DESKTOP-VALIDATION.md) |
| ソースを変更・実行する | [開発手順](DEVELOPMENT.md)、[画面の構成](../frontend/README.md) |
| 現在のAPIを確認する | [配布版API](DESKTOP-API.md) |
| 要件・設計を確認する | [要件](REQUIREMENTS.md)、[外部仕様](design/EXTERNAL-SPEC.md)、[内部仕様](design/INTERNAL-SPEC.md) |
| 直近の4改善を確認する | [改善要件](design/improvements-2026-12-08/REQUIREMENTS.md)、[検証結果](design/improvements-2026-12-08/VERIFICATION.md) |
| 過去の仕様・経緯を調べる | [旧Web試作版の資料](archive/web-prototype/README.md) |

## ソース内の場所

| 場所 | 用途 |
| --- | --- |
| `backend/desktop/` | 現在のランチャー、認証、設定、データ保存、ホーム等 |
| `backend/app/` | 検索・動画情報等の共通処理と旧Web試作版の起動入口 |
| `frontend/desktop/` | 現在の画面・カード・再生パネル |
| `frontend/tests/`、`backend/tests/` | 回帰テスト |
| `docs/` | 現在の使い方・API・検証記録 |
| `docs/design/` | 要件に対応する設計と確認結果 |
| `docs/archive/web-prototype/` | 過去の手順・仕様の保管先 |
| `packaging/`、`scripts/`、`.github/workflows/` | ビルド・配布・自動確認 |
| `dist/` | ローカルで生成した配布物。GitHubには登録しない |

`frontend/index.html` など直下の旧画面は互換性確認用として残っています。現在の画面の編集先は `frontend/desktop/` です。
ソース内に個人のAPIキー・視聴履歴・設定を入れて共有しないでください。

## 人気動画・利用枠の改善（2026年12月8日）

- [人気動画の入れ替えと検索APIの利用枠](design/home-quota-2026-12-08/REQUIREMENTS.md)：日本向け人気チャート、候補の入れ替え、残量の目安、制限時の停止。外部・内部仕様は承認済み。[実装・検証記録](design/home-quota-2026-12-08/VERIFICATION.md)も参照。

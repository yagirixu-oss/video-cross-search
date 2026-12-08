# アプリ配布版 API 1.0.0-dev

起動方法は `python -m desktop.launcher` または配布用exe/app。従来の `uvicorn app.main:app` とは認証・保存先が異なる。
待受先は127.0.0.1のみ。画面と同一オリジンを使う。別ポートのLive ServerへCORSを許可しない。
ニコニコ用の専用HTML/JS/CSSのGETだけ、同一ポートのlocalhost別名を許可する。本体画面・API・認証は別名ではアクセスできない。

## セッション

ランチャーがURLのフラグメントに渡す一回限りの起動券を `POST /api/session` の `{"token":"…"}` で交換する。
有効期間は120秒。Originの一致が必須。HttpOnly・SameSite=StrictのCookieとcsrf_token、app_version、asset_versionを返す。
再読み込みでは `GET /api/session`。アプリの再起動でセッションは失効する。

以降の `/api/` はCookieを要求する。更新操作には同一Originと `X-CSRF-Token` も必須。
`/health` は状態・app_version・asset_versionだけを返す。APIキーと個人情報を返さない。
`POST /api/launcher/open` はOSユーザー専用制御ファイルのBearer値だけで再入場券を発行する、ランチャー専用の窓口。

## 画面から使う窓口

| メソッド・パス | 入力と動作 |
| --- | --- |
| GET /api/settings | 設定、キー設定済みか、保存先、好みのgeneration、版。キー本体は返さない。 |
| PATCH /api/settings | onboarding_complete、record_open、record_playback、recommendations、personalized_searchの必要なboolと、default_video_action=internal/external、youtube_search_daily_limit=1～1000000の整数（初期値100）。開き方の変更だけでは推薦・記録許可を無効化しない。 |
| PUT /api/settings/youtube-key | `{"key":"本人のキー"}`。カテゴリAPIで接続確認後、OSの資格情報ストアへ保存。失敗時は既存設定を保持。 |
| DELETE /api/settings/youtube-key | キーを削除。履歴・いいね・保存は残す。古いキーの候補・検索キャッシュは破棄。 |
| GET /api/usage | DBから検索の使用数・残り目安・制限理由・解除予定を返す。外部通信なし。 |
| GET /api/genres | all、music、gameと表示名。 |
| GET /api/search | q・target・sort・period・youtube_format・personalized・cursor・genre。単独サイトでも合計12本を目標に不足分を補充。検索補正の信号は履歴だけ。 |
| GET /api/home | target=all/youtube/niconico、genre=all/music/game、feed=auto/popular/personalized、任意のpage。外部API検索は行わず、候補と更新要否を返す。 |
| POST /api/home/refresh | target、genre、feed、mode=auto/manual。人気は初回・6時間経過時に候補取得。manualで保存候補を入れ替え、autoは閲覧中の順序を保持。候補内の入れ替えに60秒待ちはない。おすすめ検索は20回/日と全体の日次枠の両方を適用。 |
| GET /api/library | kind=liked/saved、任意のpage。24件ずつ。期限切れの動画情報だけID照会で更新。 |
| PUT /api/library/{platform}/{video_id} | liked、savedの必要なboolとexpected_revision。反転命令ではなく希望する状態を送る。 |
| GET /api/history | 件数と最新100件。OSユーザーのプロフィールで本人を区別。 |
| POST /api/history/open | video_id、title、任意のauthor_id・author_name。開封をclickとして記録。同じ動画の60秒以内は重複扱い。 |
| POST /api/history/manual | ニコニコを見たという本人の申告。 |
| POST /api/history/import | Takeoutの視聴履歴JSON配列。10MiB以内。 |
| GET /api/playback/youtube/{video_id} | 公式情報による埋め込み可否・子供向け等と、記録許可を確認。 |
| POST /api/history/playback | permitとseconds。10秒条件、短期許可、記録設定の世代を確認して保存。 |
| DELETE /api/history | 履歴・履歴由来の推薦・再生許可・個人向け検索カーソルを無効化。いいね・保存は保持。 |
| POST /api/migration/legacy | 下記の二段階で旧DBを取り込む。 |
| POST /api/app/quit | 応答後にサーバーを終了。 |

検索のVideoにnative_genre、common_genre、liked、saved、library_revisionを追加した。
ホームはitems、mode、sources、next_page、generation、batch_id、fetched_at、ranked_at、refresh_due、reasons等を返す。
ホームのfeed指定時はstate=ready/disabled/no_preferences/no_topicsで空の理由も返す。指定省略のautoは旧呼出との互換用。
検索はdisplay_goal=12、stop_reasons（filled/exhausted/fetch_limit/deadline/provider_error）を返す。
YouTubeの種類指定は50候補ずつ取得。1操作で各サイト最大3ページ・全体20秒まで。未表示候補を保持し、同じ続きトークンの再送は同じページを返す。
libraryのunavailable_metadataは情報を再確認できなかったID。登録関係を失わず、元サイトリンクと解除操作を提供する。

## 保存の競合とページ送り

登録状態が希望どおりなら、同じPUTの再送を成功として返す。値が変わる更新でrevisionが異なる場合は409と最新状態を返す。
片方だけ指定したときはもう片方を変えない。両方解除したら登録行を削除する。
検索・ホーム・一覧のカーソルは別形式。条件や世代を変えて使い回さない。
失効は410、ホーム途中の履歴削除・推薦設定変更・キー変更等の無効化は409。通常の履歴・いいね・保存の追加だけでは閲覧中の続きを失効させない。

## 旧DB取り込み

最初はSQLiteファイルをapplication/octet-streamで送る（50MiB以内）。同じブラウザーの旧識別値をX-Legacy-Tokenに付ける。
一致した本人分だけの件数・対象外件数・確認用ticketを返し、この時点では移行しない。
次にapplication/jsonの `{"ticket":"…"}` で確定する。ticketは2分・一回限り。
原本は読み取り専用、テーブルと値を検証。自動的に所有者を変更せず、一度成功した後の再移行は409。

## エラーと記録

主なHTTP状態は401=起動セッション失効、403=Host/Origin/CSRF不一致、409=状態変更、410=期限切れ、422=入力・接続設定、503=保存処理等の失敗。
通常検索は片側成功なら200＋サイト別エラー、全対象失敗なら502。ホームは利用できる前回候補とnoticeを返す場合がある。
HTTPエラーの文字列はdetail、認証・保存等はerror.message。入力値、APIキー、外部の生エラー本文は返さない。
ログは処理種別と伏せたコードを中心にし、検索語やタイトルを含めない。

## 検索の利用枠

GET /api/usageはserver_time、youtube_search、niconico_searchを返す。YouTubeにはstatus、estimated=true、used、limit、remaining_estimate、reset_at、blocked_until、reason、home_used、home_limitを含む。キー未設定はstatus=unconfigured、残量null。ニコニコには未公開の日次残量を作らない。
日付はAmerica/Los_Angeles、日時はUTC。画面でローカル時刻に変換する。使用数はsearch.list送信直前にSQLiteで原子的に予約する。キャッシュ・未表示候補・videos.listは計数しない。
SourceStatusにretry_at、reason、buffered_countを追加。local_daily_limit、provider_daily_limit、rate_limited、busyを区別する。古いquota_exceededコードとの互換を維持する。
検索が一部制限中でも、元のtargetと続き位置を保持して取得可能なサイト・候補だけ返す。

人気は日本向けvideos.listチャートとニコニコ30日上位を、各サイト・ジャンル最大50本、6時間キャッシュする。表示順を固定し、同じGET/ページの再送で一巡を二重に進めない。preserve_listing=trueの応答は既存の追加表示を差し替えず、状態だけ更新する。
DBスキーマは5。更新前バックアップを作り、既存の設定・履歴・登録・api_usageを引き継ぐ。

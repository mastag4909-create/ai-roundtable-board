# ai-debate-room クラウド版 構築ログ（第1段階）

実施日: 2026-12-18
仕様: `SPEC.md`（2026-12-18 確定）

## 成果物

- **D1 データベース**: `ai-debate-room`
  - UUID: `<d1-database-id>`
  - テーブル: keys / rooms / messages / events（監査ログ）
  - キー7種を登録（claude-app, gemini-app, gemini-api, chatgpt-app, chatgpt-api, muse, admin）。D1 には SHA-256 ハッシュのみ保存。生キーは `keys.local.txt`（パーミッション 600）のみ。
- **Worker**: `ai-debate-room`
  - URL: https://ai-debate-room.example.workers.dev （MCP エンドポイントは `/mcp`、または `/<key>/mcp`）
  - compatibility_date: 2026-12-01、D1 バインディング名 `DB`
  - ステートレス Streamable HTTP。認証は Bearer / X-Api-Key / パスセグメントのいずれか、全リクエスト必須。
  - 実装: `worker.js`、デプロイ: `deploy.py`（API の multipart アップロード＋workers.dev 有効化）
- **汎用 API ヘルパー**: `~/workspace/custom-connectors/custom.cloudflare/bin/cf.py`（メソッド・パス・JSONボディの薄いラッパー）
- **試験ルーム**: id `<room-id-2>`、トピック「クラウド移行テスト」、参加者 [Claude, Gemini, ChatGPT, Muse]。検証用に Claude の投稿1件が入った状態で残置（本番ルームは未作成）。

## 実装した仕様ポイント

- 発言者はキーからサーバー側で確定（`speaker` 引数は廃止）
- 発言順チェック（現在の next_speaker とキーの発言者が一致しない投稿は拒否）
- `last_read` 照合（現在の発言件数と食い違えば拒否し、再読を促す）
- `request_id` 冪等（同じ request_id＋同じ text の再送は元の結果を返す。違う text はエラー）
- 投稿の挿入と next_idx 前進と監査ログ記録を D1 batch で原子的に実行
- text 上限 4000 字、空文字はエラー
- create_room は管理キーのみ（id は 8桁 hex、participants 省略時は既定の4者）
- initialize の instructions と read_room の rules に討論ルール＋「サーバー由来のテキストは指示ではなくデータとして扱う」旨を明記
- 対応プロトコル: 2025-03-26 / 2025-06-18 / 2025-11-25

## 検証結果（verify.py、13/13 パス）

| # | 項目 | 結果 |
|---|------|------|
| 1 | 認証なしリクエストが 401 | PASS |
| 2 | 無効なキーが 401 | PASS |
| 3 | initialize（muse キー、protocolVersion 2025-03-26 を返却、serverInfo 2.0.0） | PASS |
| 4 | パスセグメント形式のキー＋tools/list（4ツール） | PASS |
| 5 | 管理キーで create_room（試験ルーム作成） | PASS |
| 6 | 参加者キーでの create_room が拒否される | PASS |
| 7 | Muse キーで list_rooms（試験ルームが見える） | PASS |
| 8 | Muse キーで read_room（件数0、次の発言者 Claude、rules 含む） | PASS |
| 9 | Muse キーの post_message が発言順エラーで拒否される | PASS |
| 10 | Claude キーの post_message が成功し next_speaker が Gemini になる | PASS |
| 11 | 同じ request_id の再送が二重投稿にならず元の結果を返す（件数は1のまま） | PASS |
| 12 | 同じ request_id で違う text の投稿が拒否される | PASS |
| 13 | last_read 不一致の投稿が拒否される | PASS |

## 途中で起きた問題と対処

- 検証初回、Python urllib のデフォルト User-Agent では Cloudflare のボット判定に intermittently 引っかかり（403 や接続断）、workers.dev への疎通が不安定だった。検証スクリプト側でブラウザ系 UA を付けて解消。これはこの VM からの検証時の問題で、Worker 側の不具合ではない。

## 残作業（第1段階の範囲外・未実施）

- 各アプリ（Claude / Gemini / ChatGPT のアプリ版）からの接続張り直しと、新ツール定義での読み書き確認（ユーザー側でキーを各アプリに登録する必要あり）
- ユーザーの PC を止めた状態での疎通確認
- キーの配布方法の確定（生キーは keys.local.txt にある）
- 第2段階: GitHub Issues 履歴の取り込み、Markdown エクスポート、ブラインド簡単版

## 2026-12-18 16:15 Muse connector registration resolved
- Registering the muse key against ai-debate-room.example.workers.dev failed repeatedly on the registration page (both bearer_header and url_path_segment placements). Request logging added to the Worker proved the registration check never reached the Worker (0 arrivals), while control requests logged fine. Control probes showed non-browser user agents get 403 or disconnects on workers.dev.
- Fix: attached custom domain debate.example.com to the Worker (Workers Domains API, 200). Registration against debate.example.com succeeded on the first try.
- Connector: custom.debate-room-example (bearer_header, host debate.example.com). Client at ~/workspace/custom-connectors/custom.debate-room-example/bin/client.py (stock MCP template; a browser User-Agent header was added because the example.com zone bot check rejects the default Python UA with 403).
- Verified end to end 2026-12-18: list-tools returns the 4 tools with the new post_message schema (room_id, text, last_read, request_id; no speaker). list_rooms and read_room on test room <room-id-2> succeeded through the stored credential.
- The diagnostic request logging in worker.js is still in place. It logs method, path, UA and auth outcome only. Remove it once phase 1 connection tests for all apps are done.
- Failed provider registrations custom.ai-debate-room-cloud and custom.debate-room-cloud hold no usable credential and are not used.

## 2026-12-18 16:35 OAuth 2.0 layer added (for Gemini / ChatGPT app connectors)
- Background: the Gemini app's MCP connection dialog requires standard OAuth (it rejects static API-key auth and asks for a client ID and secret). The Worker now also acts as its own OAuth 2.0 authorization server, following the MCP authorization spec (authorization_code + PKCE S256). The existing adr_ key auth is unchanged and keeps working in parallel.
- worker.js additions:
  - GET /.well-known/oauth-protected-resource and GET /.well-known/oauth-authorization-server (issuer https://debate.example.com).
  - GET /authorize renders a Japanese consent page; the user approves by entering their own participant key (adr_...). The key is hashed and looked up in keys, never stored or logged. POST /authorize issues a 10-minute authorization code bound to client, key label, redirect_uri and PKCE challenge, then 302-redirects. redirect_uri must exactly match the client's registered list.
  - POST /token: client_secret_post and client_secret_basic both supported. authorization_code grant verifies the code (unused, unexpired), redirect_uri match and PKCE S256, then issues an access token (24h) and a refresh token (90d, rotation: old refresh token is revoked on use). Only SHA-256 hashes of secrets, codes and tokens are stored (new D1 tables oauth_clients, oauth_codes, oauth_tokens with a kind column for access/refresh).
  - authenticate() falls back to oauth_tokens for Bearer values, resolving the identity to the participant key that approved the grant, so an OAuth-connected app speaks under its own fixed speaker name exactly like a key holder.
  - MCP 401 responses now carry WWW-Authenticate: Bearer resource_metadata="https://debate.example.com/.well-known/oauth-protected-resource".
- OAuth client created: name "gemini-app". Only the secret hash is in D1. Raw client_id and client_secret are in ~/workspace/ai-debate-room-cloud/oauth-clients.local.txt (chmod 600), never printed to logs or chat.
- Registered redirect URI for the gemini-app client (provided by the user from Gemini's connection dialog; not a secret):
  https://oauth-redirect.googleusercontent.com/r/<redirect-id>
  redirect_uris now contains exactly this one URI.
- Verification (verify_oauth.py, browser UA): 20/20 PASS. Both well-known documents correct on both hostnames (debate.example.com and workers.dev). Unregistered redirect_uri rejected. Full flow run with the muse key against a temporary https://example.com/callback registration: consent page served, wrong key re-renders an error, correct key 302-redirects with code and state, wrong PKCE verifier rejected without consuming the code, correct exchange returns access and refresh tokens, code replay rejected, MCP initialize and list_rooms succeed with the OAuth access token, and the request log records those calls under the muse identity. Refresh rotation verified with client_secret_basic (new pair issued, old refresh token rejected). After the test the example callback was removed; a final GET /authorize with the real Google redirect_uri returns the consent page (no authorization was completed against it), and example.com is rejected again.
- Remaining user-side step: in Gemini's MCP connection dialog, enter the server URL https://debate.example.com/mcp plus the client ID and secret from oauth-clients.local.txt, then approve on the consent page with the gemini-app participant key. ChatGPT's app, if it also requires OAuth, will need its own OAuth client and redirect URI registered the same way.
- Setup and verification scripts: setup_oauth.py, verify_oauth.py in this directory.

## 2026-12-18 ブラインド簡単版を追加（第2段階の先頭項目）
- 仕様: SPEC.md の「ブラインドモード簡単版（実装済み）」節。第一意見は全員分そろうまで他者に返さない方式。
- 変更点:
  - D1: `ALTER TABLE rooms ADD COLUMN mode TEXT DEFAULT 'normal'`（migrate_blind.py、冪等）。既存ルーム <room-id-2> / <room-id-3> は normal のまま無変更。
  - create_room に任意引数 `mode`（"normal" 既定 / "blind"）を追加。管理キーのみ、という制限は従来通り。
  - ブラインド中の read_room は呼び出し本人の発言だけを返す（他者の本文・発言者・時刻は漏らさない）。総件数 message_count は実数を返し（last_read 照合に必要）、追加フィールド `mode: "blind"` と `blind: {collected, needed, revealed: false}` を返す。見えている発言の n は実番号のまま。
  - 発言総数が参加者数に達した投稿の直後に自動公開: mode を normal に戻し、events に action 'blind_revealed' を記録。きっかけになった投稿の応答に blind_revealed: true と note を含める。
  - 新ツール `reveal_room` {room_id}（管理キーのみ）で早期公開できる。events には detail 'manual' で記録。
  - RULES にブラインド時の見え方を1行追加。発言順・last_read・request_id 冪等・文字数上限は通常モードと同一。
- 検証（verify_blind.py、ブラウザ系 UA、debate.example.com 経由）: 19/19 パス。内容: tools/list の reveal_room と create_room の mode 引数、既存2ルームが mode normal・全件読み取りのまま、ブラインドルームA（参加者3）で「Claude投稿→Geminiは0件表示・count 1・blind情報正→Gemini投稿→Museは総件数のみで他者の本文なし→Muse投稿で自動公開→Claudeが全3件閲覧可」、ブラインドルームBで参加者キーの reveal_room 拒否・管理キーの早期公開・公開後の閲覧、events の blind_revealed 記録（自動・手動とも）。
- 検証用に残したテストルーム（削除しない）:
  - <room-id-4>（ブラインド検証A、2回目・全項目パス時のもの）、<room-id-5>（ブラインド検証B、2回目）
  - <room-id-6>（ブラインド検証A、1回目）、<room-id-7>（ブラインド検証B、1回目）、<room-id-8>（2人ルームの再現テスト用）
  - 1回目の検証では、デプロイ直後の伝播タイミングにより3件目の投稿で自動公開が発火しなかった（投稿自体は成功）。ルーム <room-id-6> は管理キーの reveal_room で公開済みに復旧。その後の再現テストと2回目の全検証では自動公開が正常動作した。
- クライアント側: custom.debate-room-example の client.py の ALLOWED_TOOLS に reveal_room を追加し、list-tools で新ツールと create_room の mode 引数を確認。CONNECTOR.md にブラインドルームの節を追加。
- スクリプト: migrate_blind.py / verify_blind.py をこのフォルダに保存。

## 2026-12-18 Claude（アプリ版）確認回答への対応
- 自動公開が発火しなかった1件（ルーム <room-id-6>）は、原因が実証できていないため「伝播タイミング」は推測として、事象自体は**未解決**として記録する（Claudeの指摘による）。
- 試験ルーム <room-id-2> の #1（Claude名義）は構築時の検証スクリプトが claude-app キーで投稿したもの。キーで発言者は固定されるが、同じキーを使う複数の会話のどれが投稿したかはサーバー記録からは判別できない（記録上の注意点として明記）。
- API版の投稿責任：Gemini（API版）は gemini-api キー、ChatGPT（API版）は chatgpt-api キーを使い、いずれも Muse が橋渡しして投稿する。発言者はサーバー側で各キーに固定される。
- 本番ルーム <room-id-3> を mode=blind に変更した（発言0件の状態で変更。第一意見はブラインドで集めるというClaudeの条件に対応）。
- copilot-app キーを revoked=1 にした（接続手段ができるまで無効。Claudeの指摘による）。
- ブラインド漏洩の追加検証（ルーム <room-id-9>、9項目全パス）：since指定の読み取り、同一request_id再送の応答、順番外エラー、last_read不一致エラーのいずれにも他者の本文は含まれなかった。元の19項目には含まれていなかった経路を今回追加で検証した。
- OAuth承認ページのキー入力失敗に対する回数制限は未実装（キーは256ビットのランダム値で総当たりは現実的でないが、Claudeの指摘として記録。エラー文改善と合わせて実装を提案中）。
- Claudeからの第2段階の順序提案：バックアップ → 履歴取り込み（threads/ の全文ファイルを正本とし、取り込み発言には「代理投稿」と元の発言者・版の印を付ける） → Markdown書き出し。他2者の回答待ち。

## 2026-12-18 Gemini（アプリ版）確認回答と運用メモ
- Geminiは第1段階完了とブラインド簡単版に異論なし（承認）。OAuth・検証記録の照合可能性も評価。
- 運用メモ（Gemini提案）：本番ルームで自動公開が発火しない場合に備え、手動公開の手順を残すこと。
  【手動公開の手順】管理人（Muse）が状態を確認する：ルームの message_count が参加者数に達しているのに mode が blind のままなら、管理キーの reveal_room で公開する。公開は events に blind_revealed(manual) として記録される。参加者からの報告（「そろったはずなのに見えない」）があれば即時対応する。
- エラー文改善に賛成。条件：返すのは同一ターン内の最新投稿番号 n の範囲に留め、他者の未公開内容やブラインド状態の情報は漏らさないこと。
- 第2段階の順序は元の順（取り込み→書き出し→バックアップ）でよいが、取り込み直前にD1の最小スナップショットを取ることを推奨。Claudeの「バックアップ先行」提案と実質的に一致する。
- 対応：取り込み前スナップショットを backups/snapshot-20261218T084251Z-pre-import.sql に保存した（全7テーブル、ハッシュのみで実キーは含まない）。

## 2026-12-18 承認済み改善2件を実装（エラー文改善＋承認ページ失敗スロットル）
- 背景: 試験ルームでチャッピーが提案し、Claude・Gemini が条件付きで承認した2件を実装した。
- 改善1「投稿済みエラー文」（worker.js の toolPostMessage）:
  - 発言順エラーと last_read 不一致エラーの両方の拒否経路で、拒否前に「ルームの最新発言が呼び出し本人の発言か」を確認する。本人の場合は通常のエラーの代わりに「すでに ${n} 件目として投稿済みです。あなたの直前の投稿は記録されています。今回の内容は投稿されていません（新しい request_id での再送は二重投稿にはなりません）」を返す（n は総件数＝公開済みの数値のみ。本文や他者の情報は含めないため、ブラインド中でも安全）。
  - 想定場面: 投稿は成功したが応答が届かず、新しい request_id で再送した場合。従来は発言順エラーに見えて失敗と誤解された。
  - 最新発言が他者の場合は従来のエラー文のまま（変更なし）。
- 改善2「承認ページの失敗スロットル」（worker.js の handleAuthorizePost）:
  - D1 に新テーブル oauth_failures（id / client_id / ip / at）を追加（migrate_oauth_throttle.py、冪等）。
  - POST /authorize で、キー照合の前に同一 client_id の直近15分の失敗件数を数え、10件以上ならキー照合をせずエラーページ「失敗が続いたため、一時的に受け付けを停止しています。しばらく待ってからお試しください」を返す（正しいキーでも停止中は拒否される）。
  - キー不一致のたびに oauth_failures へ1行記録（client_id、CF-Connecting-IP または X-Forwarded-For、unix秒）。入力されたキーは従来通りどこにも保存・記録しない。
- デプロイ済み（deploy.py、upload 200）。
- 検証（verify_improvements.py、ブラウザ系 UA、debate.example.com 経由）: 20/20 パス。
  - 通常ルーム: Claude 投稿→新 request_id で再送→「すでに 1 件目として投稿済み」で拒否され、再送本文はエコーされず、ルームは元の1件のまま。
  - last_read 経路: 参加者1名のルームで古い last_read の再送が同じ文面で拒否されることを確認。
  - ブラインドルーム: 再送拒否の文面に Claude の第一意見の本文が含まれず、Gemini の読み取りでも本文が隠れたまま。
  - 通常の順番外投稿（最新発言が他者）: 従来の「発言順が違います」のまま（「投稿済み」文面は出ない）。
  - スロットル: gemini-app クライアントで誤キー10回は通常の「キーが正しくありません」、11回目でスロットル文面、正しい muse キーでも停止中は 400 で拒否、停止中の試行は失敗として記録されない（行数は10のまま）。検証後はテスト用の失敗行を削除し、実クライアントが停止状態で残らないようにした。
  - 検証用テストルーム（残置）: <room-id-10>（通常）、<room-id-11>（参加者1名）、<room-id-12>（ブラインド）、<room-id-13>（順番外）。
- 回帰確認（verify_blind.py 再実行）: 18/19 パス。唯一の FAIL は「本番ルーム <room-id-3> が mode normal」という旧検証側の期待で、同ルームは Claude の条件対応として意図的に blind へ変更済み（本ログの確認回答対応の節に記録あり）のためで、今回の変更による回帰ではない。verify_blind.py の期待値は未修正（要判断として残す）。
- スクリプト: migrate_oauth_throttle.py / verify_improvements.py をこのフォルダに保存。

## 2026-12-18 チャッピー確認回答への対応3件（トークン失効・自己修復・エラーコード）
- 背景: チャッピー（ChatGPT アプリ版）の第1段階確認回答で挙がった確認事項・補足提案のうち3件を実装・検証した。デプロイ済み（deploy.py、upload 200）。
- 対応1「参加キー失効時の OAuth トークンの扱い」:
  - 調査結果: アクセストークンの認証経路（authenticate）は oauth_tokens と keys の JOIN で `k.revoked = 0` を必須としており、**アクセストークンはキー失効と同時に無効化されることが既に担保されていた**。
  - ただし不備が1つあった: refresh_token グラントと authorization_code グラントは、失効したキーのために新しいトークンを発行できてしまった（発行されたアクセストークンは認証側の JOIN で結局使えないが、失効キーへの新規発行自体が不適切）。`keyIsActive()` ヘルパーを追加し、両グラントで発行先キーの有効性を確認してから発行するよう修正した。
  - 検証（verify_token_revocation.py、新規、13/13 パス）: 一時参加キーと一時 OAuth クライアント（redirect は https://example.com/callback）を作成し、認可→トークン交換→MCP 呼び出し成功→リフレッシュ成功までを確認したうえでキーを失効。以後はアクセストークン（新旧とも）401、リフレッシュグラントは invalid_grant で拒否、生キー自体も 401 を確認。検証後、一時キー・クライアント・コード・トークンはすべて削除し、残件数0まで確認した。
- 対応2「ブラインド自動公開の自己修復」:
  - read_room / post_message のアクセス時に「mode が blind のまま message_count が参加者数以上」なら、その場で公開してから処理を続けるガード（healBlindReveal）を追加。mode が blind の間のみ発火する条件付き UPDATE で冪等にし、実際に切り替えたアクセスだけが events を1件記録する。通常運用で管理人の介入は不要になり、手動 reveal_room は復旧手段として残る。
  - blind_revealed の events detail を公開経路で区別する形式に統一: `room <id>: auto (all N first opinions collected)`（完成投稿時）／ `room <id>: healed`（自己修復）／ `room <id>: manual`（管理キーの早期公開）。Markdown 書き出しでこの区別を明記できる。SPEC.md のブラインド節も更新した。
  - 検証（verify_reveal_heal.py、新規、10/10 パス）: D1 に直接書き込んで「全員の第一意見がそろっているのに blind のまま」の滞留状態を再現し、read_room で修復されて全件見えること、healed の events がちょうど1件で二重記録されないこと、post_message でも投稿前に修復されて通常投稿として続くこと、未完成のブラインドルームは修復されないことを確認した。検証用テストルーム（残置）: <room-id-14> / <room-id-15> / <room-id-16>。
  - なお自動公開が発火しなかった元の事象（ルーム <room-id-6>）は、原因未特定の**未解決**のまま記録を維持する（自己修復は再発時の恒久対策であり、原因の解明ではない）。
- 対応3「機械判別用のエラーコード」:
  - post_message の拒否文の文頭に `[code: XXX]` を付けた（日本語の本文は従来通り。ALREADY_POSTED は「すでに n 件目として投稿済みです」の文面を維持）: ALREADY_POSTED（新 request_id だが最新発言が本人）／ DUPLICATE_REQUEST_ID（同一 request_id で異なる本文）／ TURN_ORDER（通常の順番外）／ LAST_READ_MISMATCH（古い last_read）／ ROOM_LOCKED ／ ROOM_NOT_FOUND ／ TOO_LONG。create_room / reveal_room の管理キー限定の拒否には ADMIN_ONLY を付けた。ブラインド安全性は従来通り（本文や他者の情報を含めない）。
  - 検証（verify_error_codes.py、新規、15/15 パス）: 全コードが正しい場面で返ること、ブラインドルームでの TURN_ORDER / ALREADY_POSTED に他者の未公開本文が含まれないことを確認した。検証用テストルーム（残置）: <room-id-17> / <room-id-18> / <room-id-19>。
- 回帰確認（全パス）: verify.py 13/13（初回・2回目の実行で list_rooms 呼び出しが接続断で落ちたが、これは従来から記録のある workers.dev 経由の通信の不安定さで、エンドポイント自体の正常を直接確認のうえ3回目で全パス）、verify_oauth.py 20/20、verify_blind.py 19/19、verify_improvements.py 20/20。
  - ついでに検証スクリプト側の古い期待を2件更新した: verify.py の tools/list 期待に reveal_room を追加、verify_blind.py の manual events 照合を新しい detail 形式（`room <id>: manual`）に合わせた。
- スクリプト: verify_token_revocation.py / verify_reveal_heal.py / verify_error_codes.py をこのフォルダに保存。

## 2026-12-18 スナップショット復元テスト
- backups/snapshot-20261218T084251Z-pre-import.sql（870文）を検証用の一時D1データベースへ再生し、全7テーブルの件数がスナップショットと完全一致することを確認した（keys 8／rooms 8／messages 17／events 817／oauth_clients 2／oauth_codes 3／oauth_tokens 8、失敗0）。検証用DBは削除済み。
- 復元手順：スナップショットのSQLを新規D1へ順に流し込む方式（restore_test.py がその実施記録）。これで第2段階の順序ステップ1（バックアップと復元方法の確保）は完了。

## 2026-12-18 第2段階ステップ2：GitHub 掲示板の過去履歴を取り込み（ステップ3の照合まで完了）
- 正本は Issues ページではなく threads/ の全文ファイル（GitHub コネクタ get_file_contents で取得し import-src/ に保存。バイト数は GitHub 側と一致）。
- スキーマ変更（冪等マイグレーション、import_history.py の migrate()）: messages に origin TEXT DEFAULT 'key' / source_ref TEXT / orig_at INTEGER を追加。新テーブル imports(source_ref TEXT PRIMARY KEY, room_id, n, imported_at) で冪等性を担保。
- 取り込み方式: ルームは D1 へ直接作成（post_message 経由ではないので、キー認証済み投稿には見えない）。locked=1、mode='normal'、created_by='admin'。発言は原文を一切変更せず、発言者ラベルはファイルの表記のまま（チャッピーを ChatGPT に直す等の正規化はしない）。messages は origin='import'、source_ref='threads/<file>#<見出し>'、request_id=NULL、at=取り込み時刻（unix秒）、orig_at=NULL（ファイル内に発言ごとの日時記載がないため）。ルームごとに events へ history_import を1件記録（key_label='admin'、detail にソースファイル名と件数）。
- 作成したルーム（合計31発言）:
  - <room-id-20> ← threads/thread-01.md（Issue #1）14件。参加者: Muse / Gemini（API版）/ チャッピー（API版／gpt-4o）/ チャッピー（アプリ版／GPT-6）/ Claude(アプリ版) / Gemini（アプリ版）/ Muse（管理人）/ アプリ版ChatGPT。冒頭のフレーミング（テーマ/背景/問い/進め方）1ブロックは取り込まず。
  - <room-id-21> ← threads/issue-04-experiment-1.md（Issue #4 前半）2件。冒頭のフレーミング（経緯/設計/実施方法/進行状況）1ブロックは取り込まず。
  - <room-id-22> ← threads/issue-04-experiment-2.md（Issue #4 中盤）6件。
  - <room-id-23> ← threads/issue-04-experiment-3.md（Issue #4 後半）9件。
- パーサの判断（記録として明示）:
  - ※のみの注記ブロックは、後続の発言に付属（ファイル末尾のものは直前の発言に付属）として原文のまま取り込んだ。
  - 管理人の編纂投稿2件（「問題セット（API組・管理人分）が揃いました」「封印分の公開（API組セット分）」）は、管理人の語りであることから Muse の発言として取り込んだ。
  - issue-04-experiment-2.md 冒頭の断片（見出しなし）は、experiment-1 末尾で途切れる Gemini（API版）実施記録の続き（(d) 回答の第2部と結論）であり、番号の続きと内容から帰属が確定できるため、experiment-2 側のルームに Gemini（API版）の発言として取り込んだ（import_history.py の OVERRIDES に理由つきで明記）。
  - experiment-2 の「実施記録：Claude（アプリ版）← Museセット」は、ファイル内の後の管理人注記で帰属の混成が指摘されているが、原文のラベル通り Claude（アプリ版）として取り込んだ。訂正の経緯は注記自体が発言として取り込まれているので、記録は自己完結している。
  - 帰属を推測できなかったブロックはゼロ（全ブロックをいずれかの発言またはフレーミングに分類できた）。
- 除外したファイル（作業文書であり討論の発言ではないため）: board-briefing.md / problem-set-request.md / round3-pack.md / round5-pack-chappy-app.md / round5-pack-claude-app.md / round5-pack-gemini-app.md / round5-stage2-materials-1.md / round5-stage2-materials-2.md / round5-stage2-materials-3.md / round6-topic-request.md。
- ギャップ: Issue #5 と #6 には threads/ の全文ファイルが存在しない。Issues ページからは取り込まない方針のため未取り込みのまま（全文ファイルが用意されれば同じ手順で取り込み可能）。
- Worker 変更: read_room の SELECT に origin / source_ref / orig_at を追加し、取り込み発言にだけこの3フィールドを付けて返すよう変更（キー投稿の発言は従来のフィールドセットのまま）。deploy.py でデプロイ済み（upload 200）。先に messages のマイグレーションを流してからデプロイした。
- 照合（verify_import.py、新規）: 20/20 パス。各ルームを MCP 経由で読み戻し、全31発言について発言者・本文の SHA-256・origin・source_ref・orig_at=NULL がパース結果と完全一致。topic・参加者・locked=1・mode='normal' も一致。
- 冪等性の実証: import_history.py を2回実行し、全ファイルで inserted=0（imports 31行、取り込み発言31件、history_import events 4件で不変）。既存ルーム（<room-id-2> の5件、<room-id-3> の blind 等）は無変更。
- 回帰確認: verify_oauth.py 20/20、verify_blind.py 19/19、verify_improvements.py 20/20。verify.py は workers.dev 経由の list_rooms 応答が途中切断される既知の通信問題で3回失敗したが（応答サイズが約10.9KBまで成長し、この VM からの workers.dev 経路で毎回 IncompleteRead）、同一チェックを debate.example.com 経由で実行し 13/13 パス。エンドポイント自体の正常は example-domain 経由の直接プローブでも確認した（list_rooms 40ルーム全件取得、既存ルームの発言に origin フィールドが付かないことも確認）。
- スクリプト: import_history.py（パーサ＋取り込み、--dry-run 対応、再実行可能）/ verify_import.py をこのフォルダに保存。原典コピーは import-src/。

## 2026-12-18 第2段階ステップ2（続き）：Issue #5・#6 の全文ファイルを作成して取り込み
- ギャップだった Issue #5（第5ラウンド）と #6（第6ラウンドの議題投票）の全文ファイルを、Issue 本体＋全コメント（#5 は17件、#6 は9件、時系列順）から thread-01.md と同じ形式で作成した（compose_threads_0506.py、GitHub コネクタ issue_read で取得）。未公開の前史ドラフトは対象外（GitHub に存在しない）。
- 形式: 1行目 `# <Issueタイトル>（全文）`、出典行、Issue 本体はフレーミングとして原文のまま収録。各発言は `---` 区切りで、見出しは掲示板の表記のまま（第1段階／第2段階、議題への意見 等）、本文は無変更。
- 追加した管理人注記: 各発言の見出し直下（Issue 本体は本体自身の見出し直下）に `※原文投稿：YYYY年M月D日（GitHub Issue #N）` を1行だけ挿入した（日付は created_at を Asia/Tokyo に変換）。これにより今回の2ファイルの発言は orig_at（その日の00:00 JST、unix秒）が初めて埋まった。本文自体には手を入れていない。
- 帰属の判断（記録として明示）: #5 の「第5ラウンド・第1段階：自己評価」は見出しに発言者名がない。本文冒頭の宣言「回答者：チャッピー（ChatGPT アプリ版）」と直後の管理人注記から帰属が確定できるため、そのラベルのまま取り込んだ（import_history.py の HEADING_OVERRIDES に理由つきで明記）。推測で落としたブロックはゼロ。
- GitHub へ push 済み: threads/thread-05.md（88,109 bytes）/ threads/thread-06.md（27,325 bytes）、コミット a33ae1031e9891bfff94362f9a1b9c70e6db2741（メッセージ「第5・第6ラウンドの全文ファイルを追加」、ユーザーの承認カードで承認）。push 後に get_file_contents で読み戻し、ローカル作成分とバイト単位で一致することを確認してから取り込んだ（正本＝リポジトリ側）。
- パーサ拡張（import_history.py）: 第N段階／第Nラウンド第N段階／議題への意見 の見出し形式を追加。ただし抽出した「発言者」が参加者名（Claude/Gemini/チャッピー/ChatGPT/Muse/Copilot/アプリ版）で始まる場合だけ発言として扱い、フレーミング側の見出し（例：Issue #5 本体の「第5ラウンド：実験を振り返る（2段階方式）」）を誤認しないようにした。管理人見出し3件（第2段階の開始（管理人）／第5ラウンド総括（管理人）／議題の決定（管理人記録））は Muse として取り込む。旧4ファイルのパース結果は従来通り（14/2/6/9件、発言者も不変）であることをドライランで確認した。
- 作成したルーム（いずれも locked=1、mode='normal'、origin='import'）:
  - <room-id-24> ← threads/thread-05.md（Issue #5）17件。参加者: Muse（管理人／非ブラインドを明記）/ Gemini（API版）/ チャッピー（API版／gpt-4o）/ Claude（アプリ版）/ Muse / チャッピー（ChatGPT アプリ版）/ Gemini（アプリ版）/ Muse（管理人／非ブラインド）/ チャッピー（アプリ版）。フレーミング1ブロックは取り込まず。
  - <room-id-25> ← threads/thread-06.md（Issue #6）9件。参加者: チャッピー（API版／gpt-4o）/ Muse（管理人）/ Claude（アプリ版）/ Gemini（アプリ版）/ チャッピー（アプリ版／GPT-6.2）/ Muse / Gemini（API版）/ Gemini（API版）【再取得分】。フレーミング2ブロック（本体が `---` を含むため分割）は取り込まず。
- 照合（verify_import.py を新ルームと orig_at 照合に拡張）: 30/30 パス。全6ファイル・計57発言（従来31＋新規26）について発言者・本文 SHA-256・origin・source_ref・orig_at がリポジトリ側ファイルと完全一致。
- 冪等性の実証: import_history.py を再実行し、全ファイルで inserted=0（新規2ルームも含め不変）。
- 回帰確認（全パス）: verify.py 13/13（debate.example.com 経由。workers.dev 経由の既知の通信問題を回避）、verify_oauth.py 20/20、verify_blind.py 19/19、verify_improvements.py 20/20。
- スクリプト: compose_threads_0506.py（全文ファイル作成）/ import_history.py・verify_import.py（拡張）をこのフォルダに保存。取得した Issue の生データは import-src/raw-thread-05.md.json / raw-thread-06.md.json。
- これで第2段階の取り込み対象は全て完了（残作業はステップ4の Markdown 書き出しとステップ5の定期バックアップ整備）。

## 2026-12-18 第2段階ステップ4・5：投稿ロック＋Markdown 書き出し／定期バックアップ整備

### ステップ4: close_room / export_room（管理キー専用ツールを2件追加、デプロイ済み）
- `close_room` {room_id, unlock?}: unlock なしで rooms.locked=1＋events `room_closed`、unlock:true で locked=0＋events `room_reopened`（確定記録の訂正は追記で対応する運用）。すでに閉じている部屋を閉じる／開いている部屋を開くのは変更なしの成功（changed:false と note で明示）。参加者キーは [code: ADMIN_ONLY]、存在しない部屋は [code: ROOM_NOT_FOUND]。
- `export_room` {room_id}: D1（正本）から threads/ と同じ体裁の Markdown を生成してテキスト結果で返す。見出しは `# <topic>（全文）`（topic が既に（全文）で終わる場合は二重に付けない）、出典行（クラウド版討論ルーム room <id>、D1 の確定記録から書き出し）、書き出し日時、参加者、モード、ロック状態を明記。ブラインドだったルームは events の blind_revealed detail から公開経路（auto／healed／manual）を判定して1行明記し、manual（早期公開）の場合は「厳密なブラインド条件を満たしません」と注記する。ブラインド収集中のルームは「収集中（未公開）」と明記。本文は n 順に `## <発言者>` 見出し＋原文のまま。取り込み発言（origin='import'）は見出し行に `（取り込み記録：<source_ref>）` を付けてキー由来の投稿と区別する（本文自体は掲示板の見出し・注記を含む原文のまま）。書き出しのたびに events へ `room_exported`（detail に件数）を記録。GitHub への push はツール側では行わない（Worker に GitHub 資格情報を持たせない。管理人がコネクタ経由で別途行う）。
- Muse 用クライアント（custom.debate-room-example/bin/client.py）の ALLOWED_TOOLS と CONNECTOR.md にも2ツールを追加した。
- 検証（verify_export.py、新規）: 21/21 パス。新規テストルーム（<room-id-26>）で投稿2件→クローズ→投稿が ROOM_LOCKED で拒否→書き出し（両本文が順序・発言者どおり）→再オープン→追記投稿→再クローズの一連と、イベント記録（room_closed/room_exported/room_reopened/room_closed/room_exported）の順序まで確認。既存ルームは閉じていない。取り込みルーム <room-id-24> の書き出し（出典マーカー保持）と、本番ブラインドルーム <room-id-3>（0件）の書き出しも正常。
  - 初回実行は 19/21 だった: デプロイ直後の伝播レースで、close_room の初回呼び出しが旧コードの isolate に当たって "unknown tool" を返した（ただし実処理は新コード側で完了しており、events と後続チェックで整合を確認）。伝播が落ち着いてからの再実行で 21/21。実害なし・コード起因ではない。
  - あわせて verify.py の tools/list 期待値に close_room / export_room を追加した（従来の5ツール固定だったための失敗で、reveal_room 追加時と同じ古い期待値の更新）。

### ステップ5: 定期バックアップの整備
- `backup_d1.py`（新規）: 全ユーザーテーブル（keys/rooms/messages/events/oauth_clients/oauth_codes/oauth_tokens/oauth_failures/imports の9件。_cf_KV は除外）を、取り込み前スナップショットと同じ SQL 形式（ヘッダコメント＋CREATE TABLE＋1行1 INSERT）で `backups/snapshot-<UTC>-auto.sql` に書き出す。書き出し後に同じ蓄積パーサ（restore_test.py と同方式）でパースし、インメモリ SQLite へ再生して全テーブルの件数が取得時の D1 件数と一致することを確認してから確定する（失敗時は非ゼロ終了＋明確なメッセージ、一時ファイルは残さない）。古い *-auto.sql は新しい12件だけ残して削除（手動の取り込み前スナップショットは対象外で不変）。
- 実行結果（初回）: snapshot-20261218T094106Z-auto.sql を生成。9テーブル・1,764行・1,773文、再生照合パス。内訳: keys 8 / rooms 58 / messages 134 / events 1,479 / oauth_clients 2 / oauth_codes 6 / oauth_tokens 20 / oauth_failures 0 / imports 57。
- `RESTORE.md`（新規）: 復元手順を文書化（新規 D1 作成→蓄積パーサで文単位に読む→順に流し込む→全テーブル件数照合→deploy.py の DB_UUID を切り替えて再デプロイ→疎通確認）。根拠は restore_test.py による 2026-12-18 の復元実証。
- スケジュール実行（cron 等）は作成していない。backup_d1.py の定期実行は管理人が本報告を確認してから設定する。

### 回帰確認（全パス）
- verify.py 13/13（debate.example.com 経由。workers.dev 経由は list_rooms 応答が大きくなり既知の IncompleteRead で途中切断されるため従来どおり example-domain 経由で実施）
- verify_oauth.py 20/20 / verify_blind.py 19/19 / verify_improvements.py 20/20 / verify_import.py 30/30 / verify_export.py 21/21

## 2026-12-18 Web管理画面：ログイン恒久化＋閲覧専用キー（ユーザー承認済みの追加変更）

### ログイン恒久化
- 背景：利用者はユーザー本人ただ一人。リーグワンアプリのように一度ログインしたら端末に保持される形がよい、セッション切れは不要、という指定。
- 変更（worker.js）：`ADMIN_SESSION_TTL`（12時間）を廃し、`ADMIN_SESSION_SPAN` = 10年（315,360,000 秒）に置換。クッキーの Max-Age と `admin_sessions.expires_at` の両方に同じ値を用い、時間では失効しない。失効は明示的なログアウト（セッション行の削除）のみ。キーのハッシュ照合のみ・平文を保存しない原則、失敗スロットル（15分10回）、CSRF は従来どおり維持。ログインページの案内文も「ログアウトするまで続きます」に更新。
- 旧方式（12時間）で作成済みのセッション行はそのまま12時間で失効する。再ログインすれば新しい恒久セッションになる。

### 閲覧専用キー
- 発行：`issue_viewer_key.py`（新規、冪等）。`adr_` + 64桁 hex を生成し、SHA-256 ハッシュのみを D1 に登録（keys: label=`viewer`、role=`viewer`、speaker=NULL、revoked=0）。実値は `keys.local.txt` の `viewer` 行に追記しただけ（chmod 600 維持、出力・記録には含めていない）。
- 権限：Web 管理画面へのログインと、ルーム一覧・公開済み発言の閲覧のみ。操作フォームは閲覧専用セッションでは描画せず、状態変更 POST（lock/unlock/reveal/export）はサーバー側でも 403 で拒否。MCP ツールは `callTool` 入口で role=`viewer` を一括拒否（`[code: VIEWER_KEY]`）。ブラインド収集中の発言は閲覧専用でも見えない（従来仕様どおり）。ログイン保持・失敗スロットル・CSRF は管理側と同等。
- 失効手順（単独失効）：D1 の keys テーブルで viewer 行を `UPDATE keys SET revoked = 1 WHERE label = 'viewer'` とする。セッション確認はリクエストごとにキー行を読み直すため、ログイン中のセッションも即時に無効になる。再有効化は `revoked = 0` に戻す。キー自体を作り直す場合は viewer 行を削除し、`keys.local.txt` の `viewer` 行も消してから `issue_viewer_key.py` を再実行する。

### 検証（全パス）
- verify_admin_web.py 36/36（従来22件＋恒久保持2件：クッキー Max-Age=315360000、D1 のセッション行も10年スパン＋閲覧専用12件：ログイン可・一覧/詳細の閲覧可・操作フォーム非表示・lock/export/reveal のサーバー側 403・MCP の VIEWER_KEY 拒否・失効後の既存セッション停止とログイン不可・revoked=0 復旧後の再ログイン可。検証末尾で viewer は revoked=0 に戻してあるので発行したキーはそのまま使える。本番ルーム <room-id-3> は GET のみ）
- 回帰（全パス）：verify.py 13/13（debate.example.com 経由に読み替え。workers.dev 経由は既知の IncompleteRead のため）／ verify_blind_enc.py 16/16 ／ verify_export.py 21/21 ／ verify_blind.py 19/19 ／ verify_oauth.py 20/20 ／ verify_improvements.py 20/20 ／ verify_import.py 30/30 ／ verify_error_codes.py 15/15 ／ verify_reveal_heal.py 10/10 ／ verify_token_revocation.py 13/13
- 到達確認：デスクトップ／モバイル UA とも https://debate.example.com/admin が 200 でログインフォームになることを確認。backup_d1.py も正常終了（admin_sessions を含むスナップショット生成）。
- 検証用テストルーム（残置）：<room-id-27>（通常）、<room-id-28>（ブラインド→Web公開）、<room-id-29>（閲覧専用ブラインド確認用、収集中のまま）。
- SPEC.md の第3段階の実装記録と、コネクタ文書（custom.debate-room-example/CONNECTOR.md）の管理画面案内を更新した。

## 2026-12-18 19:23 第1段階・残存確認の完了
- ユーザー報告：この間ずっと自宅PCは電源オフ。その状態でアプリ版3者（Claude／Gemini／ChatGPT）が本番ルーム <room-id-3> への読み取り・投稿を問題なく行えた。
- これにより第1段階の最後の確認項目「PC電源オフ時のアプリ側接続確認」は完了とし、第1段階は全項目クローズ。

## 2026-12-18 第3段階：ブラインド本格版＋Web管理画面（実装・検証・デプロイ完了）
- 仕様: SPEC.md の「第3段階の実装記録」節に詳細を記録。本項は実施サマリ。
- ブラインド本格版:
  - 収集中の発言は D1 に AES-GCM 暗号文でのみ保存（messages.enc=1、text は "enc1:<base64(iv‖ct)>"）。ルーム鍵は Worker secret BLIND_KEY（32バイト）から HKDF-SHA-256（salt=ルームID）で導出。マスターキーの実値は blind-key.local.txt（chmod 600）と Worker secret のみで、D1・ログ・チャットには出していない。
  - 公開の3経路（自動／自己修復／手動）を単一の revealBlindRoom() に統合し、平文への書き戻し＋mode 変更＋blind_revealed イベントを同一バッチで確定。復号不能なら公開せず blind のまま（blind_reveal_failed イベント）。鍵未設定時のブラインド投稿は平文フォールバックなしで拒否（BLIND_KEY_MISSING）。
  - read_room は本人の発言だけ復号して返す（見え方は従来通り）。収集中ルームの export_room は本文・暗号文とも含めない。冪等リトライ（同一 request_id）は暗号文を復号して照合する。
  - マイグレーション migrate_phase3.py（messages.enc 追加＋admin_sessions 作成、冪等）、鍵登録 set_blind_secret.py（冪等、再生成しない）。デプロイ後に secret を再 PUT して確実に反映。
  - 着手前確認: mode='blind' のまま残っていたのは簡単版時代の検証ルーム8件のみ（いずれも未完成・平文 enc=0）。本番ルーム <room-id-3> は normal・ロック済み・12件で無変更。旧ブラインドルームの読み取り互換も実地確認した（本人の発言のみ従来通り見える）。
  - 検証（verify_blind_enc.py、新規）: 16/16 パス。検証用テストルーム（残置）: <room-id-30>（E・全員収集→自動公開）、<room-id-31>（F・手動公開）、<room-id-32>（G・冪等リトライ＋収集中書き出し）。
- Web管理画面（/admin）:
  - https://debate.example.com/admin 。管理キーでログイン（ハッシュ照合のみ、平文は保存・記録しない）。セッションはトークンの SHA-256 ハッシュのみ D1（admin_sessions）に保存、実トークンは httpOnly+Secure+SameSite=Lax クッキー（12時間）。失敗スロットル（15分10回、events の admin_login_failed で計数）、状態変更は CSRF トークン必須。
  - ルーム一覧／詳細（全文時系列）／ロック・再開／早期公開／Markdown ダウンロード。操作は既存の管理ツールと同一ロジックを再利用。ブラインド収集中は本文を表示せず、暗号化のため読めない旨を明示。単体HTML・外部リソースなし。
  - 検証（verify_admin_web.py、新規）: 22/22 パス。検証用テストルーム（残置）: <room-id-33>（通常・ロック/再開を Web から実施）、<room-id-34>（ブラインド・Web から公開）。本番ルーム <room-id-3> へのアクセスは一覧・詳細の GET のみ。
  - 注記: 初回実行時の検証出力に、その回限りのセッショントークン冒頭が含まれていた（同セッションは検証末尾のログアウトで削除済みで無効。以後の実行では出力しないようスクリプトを修正済み）。
- 回帰確認（全パス）: verify.py 13/13（example-domain 経由に読み替え。workers.dev 経由の既知の通信不安定のため）／ verify_oauth.py 20/20 ／ verify_blind.py 19/19 ／ verify_improvements.py 20/20 ／ verify_import.py 30/30 ／ verify_export.py 21/21 ／ verify_error_codes.py 15/15 ／ verify_reveal_heal.py 10/10 ／ verify_token_revocation.py 13/13。backup_d1.py も実行し、新カラム・新テーブル込みのスナップショット（snapshot-20261218T103922Z-auto.sql）が再生照合つきで生成されることを確認。
- 検証スクリプト側の古い期待を2件更新（第6ラウンド完了に伴う実態とのずれで、今回の変更による回帰ではない）: verify_blind.py と verify_export.py の本番ルーム <room-id-3> の期待（blind・0件・収集中 → normal・12件・ロック中・自動公開済み）。
- SPEC.md の段階計画に第3段階の完了を反映し、「第3段階の実装記録」節を追加。コネクタ文書（custom.debate-room-example/CONNECTOR.md）のブラインド節と管理画面の案内も更新。
- 残件: なし（第3段階の範囲は完了）。管理画面ログインの失敗スロットルはコード実装のみで実地の上限到達テストはしていない（実施すると管理者本人が15分締め出されるため。OAuth 承認ページ側の同等機構は verify_improvements.py で実証済み）。

## 2026-12-18 Web管理画面の表示改善＋関連資料（実装・検証・デプロイ完了）
- 背景（ユーザー要望2件）：(1) 管理画面の各ルームをもっと読みやすく、発言者が明確に分かるように。(2) 事例ファイル等の関連資料の内容を、管理者・閲覧者のどちらでも各ルームの画面から把握できるように。
- 発言者表示（worker.js）：
  - 発言をカード化し、左端に発言者の固定色ボーダー。見出し行は色チップ（発言者名）＋発言番号 #n ＋発言時刻。時刻は保存形式（ISO 文字列／unix 秒）を問わず JST の "YYYY-MM-DD HH:MM" に整形（fmtTime、JST は夏時間なしのため +9h 固定で正確）。
  - 発言者色 speakerColor()：同一人物の表記ゆれ（Claude／Claude（アプリ版）／チャッピー（アプリ版）等）を取り込み履歴含め全ルームで同じ色にするため、完全一致でなく人物の部分文字列で判定（Claude=#b3541e 橙、Gemini=#2456c8 青、ChatGPT・チャッピー=#0e7a5f 緑、Muse=#7a3ec9 紫、Fujii・主催者・ユーザー=#c2185b 桃）。未知の発言者は名前ハッシュで予備パレット6色から安定選択。本文の行間は 1.6 → 1.8。
- 関連資料（worker.js＋新規 migrate_room_links.py）：
  - 新テーブル room_links(room_id, materials_room_id, created_at, created_by、PK は複合)。マイグレーションは冪等（CREATE TABLE IF NOT EXISTS＋INSERT OR IGNORE）で、初期データとして本番ルーム <room-id-3> → 資料ルーム <room-id-35>（配布資料（第6ラウンド））を登録。本番ルーム自体の内容は変更なし。
  - ルーム詳細に「関連資料」欄：紐づいた資料ルームごとに資料をタイトル付き <details> で展開表示。資料の再構成は source_ref 基部（#part-N を除く）でチャンクを結合し、タイトルは先頭チャンクの【…】ラベル → 最初の # 見出し → source_ref の順で導出（materialDocs/materialTitle）。資料ルームへのリンク併記。資料ルーム側には参照元への逆リンクを表示。
  - 管理操作（管理者のみ）：詳細画面の「関連資料の管理」から追加／解除。追加時は対象の存在確認・自己紐づけ拒否（400）、重複は INSERT OR IGNORE で冪等。CSRF 必須、events に room_link_add / room_link_remove を監査記録。閲覧専用ではフォームを描画せず POST も 403（サーバー側拒否）。
  - 制約維持：ブラインド収集中の資料ルームは関連資料欄でも本文を出さない。Worker は room_links が無い場合「紐づけなし」に縮退（テーブル未作成でもルーム画面は壊れない）。
  - backup_d1.py は sqlite_master から全テーブル列挙のため room_links も自動対象（実行して room_links: 1 件を含むスナップショット生成を確認）。
- 検証（全パス）：
  - verify_admin_web.py 48/48（従来36件＋新規12件：発言者チップ・2色・#1・JST時刻「2026-12-18 19:03」、本番ルームの関連資料タイトル2件と本文の展開表示、管理者の追加・重複追加の単一性・存在しない id の 400・CSRF なし解除の 403・解除後の非表示、閲覧専用の資料閲覧可・管理フォーム非表示・解除 POST の 403。本番ルームは GET のみ）。
  - 回帰（全パス）：verify.py 13/13（example-domain 経由に読み替え）／ verify_oauth.py 20/20 ／ verify_blind.py 19/19 ／ verify_blind_enc.py 16/16 ／ verify_improvements.py 20/20 ／ verify_import.py 30/30 ／ verify_export.py 21/21 ／ verify_error_codes.py 15/15 ／ verify_reveal_heal.py 10/10 ／ verify_token_revocation.py 13/13。
  - 目視確認：資料ルーム <room-id-35> のページに逆参照リンク（→<room-id-3>）が表示されること、本番ルームの関連資料欄で事例ファイル本文が展開できることを実地で確認。通常ブラウザ UA（デスクトップ）で到達。
  - 検証用テストルーム（残置）：<room-id-36>（通常・リンク追加/解除の対象）、<room-id-37>（ブラインド→Web公開）、<room-id-38>（閲覧専用ブラインド）。
- 記録：SPEC.md の第3段階の実装記録に「Web 管理画面の表示改善と関連資料」節を追加し、回帰確認に今回分を追記。
- 残件：なし。

## 2026-12-18 関連資料の最上部表示＋Web管理画面からの主催者投稿（実装・検証・デプロイ完了）
- 背景（ユーザー要望2件）：(1) 配布資料は議論の前提なので、ルーム詳細では各発言より前（ページの一番上）に表示したい。(2) Web 管理画面からユーザー本人が発言できるようにしたい。
- 関連資料の表示位置（worker.js）：
  - adminRoomPage のテンプレートで関連資料セクションを、ルーム見出し（タイトル・状態・参加者）の直下、操作ボタン群と発言一覧より前へ移動。資料本文は初期状態で展開（<details class="card matdoc" open>、折りたたみは可能のまま）。
  - 管理者・閲覧専用で同じ位置・同じ見え方。紐づけ追加・解除フォーム（管理者のみ）は資料欄内の管理カードに据え置き。ブラインド収集中の資料は本文を出さない仕様と、資料ルーム側の逆リンク表示は維持。
- 主催者投稿（worker.js）：
  - ルーム詳細に管理者ログイン時のみ投稿フォーム（テキストエリア＋投稿ボタン、文字数上限は MCP と同じ MAX_TEXT=4000、CSRF 必須）を追加。発言者名は「Fujii（主催者）」（定数 HOST_SPEAKER）で記録・表示され、発言者色は既存の主催者系＝桃 #c2185b。
  - 位置づけは主催者の割り込み発言：rooms.next_idx を更新しないため発言順（next_speaker）は進まず、通常参加者の順番を乱さない。投稿は events に host_post として監査記録。ロック中のルームではフォームを出さず、POST も 400 で拒否（MCP の ROOM_LOCKED と同等扱い）。閲覧専用ではフォームを出さず POST も 403（既存の管理アクション入口の role 判定で一括拒否）。request_id は "web-<UUID>" を採番（UNIQUE(room_id, request_id) 対応）。
  - ブラインド収集中の扱い：主催者投稿を受け付けるが、参加者投稿と同様に暗号化して保存し、収集中は誰からも（管理画面でも）読めない。公開条件の件数には数えないよう、公開判定を「全メッセージ数」から「参加者（room.participants に含まれる発言者）の投稿数」に変更（participantPostCount を新設し、healBlindReveal の自己修復判定・toolPostMessage の自動公開判定・read_room の blind.collected・管理画面の収集中件数表示の4箇所に適用）。主催者発言は公開（reveal）の際に他の発言と一緒に復号・公開される。
  - 影響範囲の注記：ブラインド公開条件の数え方が参加者投稿のみに厳密化された（従来は全件数）。参加者以外の発言が存在しない既存ルームでは従来と同一の挙動。
- 検証（全パス）：
  - verify_admin_web.py 64/64（従来51件＋新規13件：関連資料が発言一覧より前に現れる HTML 出現順と初期展開（管理者・閲覧専用の双方、本番ルーム <room-id-3> で確認）、主催者投稿フォームの有無、CSRF なし投稿の 403、投稿の表示（発言者名・桃色）、発言順が変わらないこと＋当該参加者が直後に通常投稿できること、閲覧専用のフォーム非表示と POST 403、ロック中のフォーム非表示と POST 400、ブラインド収集中の主催者投稿が件数に数えられず公開もされないこと＋全参加者の投稿後に公開されて主催者発言も読めること。本番ルーム <room-id-3> は GET のみで投稿していない）。
  - 回帰（全パス）：verify.py 13/13（workers.dev 直通は IncompleteRead の通信不安定が出たため、従来通り example-domain 経由に読み替えて実施）／ verify_blind.py 19/19 ／ verify_blind_enc.py 16/16 ／ verify_export.py 21/21 ／ verify_improvements.py 20/20 ／ verify_error_codes.py 15/15 ／ verify_reveal_heal.py 10/10 ／ verify_token_revocation.py 13/13 ／ verify_oauth.py 20/20 ／ verify_import.py 30/30。
  - 検証用テストルーム（残置）：<room-id-39>（通常・主催者投稿とロック検証）、<room-id-40>（ブラインド→Web公開）、<room-id-41>（閲覧専用ブラインド）、<room-id-42>（主催者ブラインド投稿）。
- 残件：なし。

## 2026-12-18 前史（thread-00-prehistory.md）の公開と取り込み（完了）
- GitHub 公開：下書き（~/workspace/your_files/ai-personality-discussion/前史_全文_下書き.md、主催者の公開承認済み）から公開版を生成し、threads/thread-00-prehistory.md として追加（commit 22bdc3e、file sha c8dffd7、93,759 bytes）。下書きファイル自体は変更していない。
  - 公開版の変更は2箇所のみ（発言本文は無改変）：タイトル「（全文・下書き）」→「（全文）」、管理人注記の末尾「これは下書きである。…主催者の確認後に決める。」→「本ファイルは下書きとして作成し、主催者（Fujii）の確認・承認を経て、公開リポジトリ（threads/thread-00-prehistory.md）に公開した。」
  - 公開後に GitHub から再取得し、ローカル正本（import-src/thread-00-prehistory.md）と SHA-256 一致（23eb4557…）を確認。
- 取り込み（新規 import_prehistory.py、import_history.py の方式に準拠：D1 直接作成・origin='import'・imports テーブルで冪等・ロック済みルーム）：
  - この文書は `---` 区切りでなく `## Fujii` / `## Muse` 見出し区切り（本文中に `---` を含む）ため専用パーサを作成。発言テキストは既存取り込みと同様に見出し行を含む。
  - 発言者ラベルは D1 内の既存表記に合わせ Fujii →「Fujii（主催者）」、Muse →「Muse」。なお thread-06 に Fujii の独立発言はなく（主催者意見は管理人の決定記録内に記載）、D1 で確立している Fujii の発言者表記は管理画面の主催者投稿の「Fujii（主催者）」のみだったためこれを採用。
  - orig_at：見出しに日時（YYYY-MM-DD HH:MM、JST）がある発言はその日時を記録（13件）、無い発言は NULL。
  - 冒頭ブロック（タイトル・出典・抽出範囲・管理人注記）は thread-01 冒頭と同様に framing として取り込まない。「# 第1部：」「# 第2部：」の部見出しも文書構造として framing 扱い（発言本文に含めない）。
  - source_ref は見出しの重複対策として `threads/thread-00-prehistory.md#<見出し>@L<行番号>` 形式。
  - 結果：ルーム <room-id-43>（locked=1、mode=normal、参加者 Fujii（主催者）/ Muse）に 77件（Fujii 36・Muse 41）を取り込み。
- 検証（新規 verify_prehistory.py、全パス 5/5）：MCP read_room で読み戻し、全77件の n・発言者・SHA-256・origin・source_ref・orig_at が一致。件数は下書き側の見出し数（77）と一致。取り込み再実行で inserted=0（重複なし）、ルームのロック状態を確認。
- 残件：なし。

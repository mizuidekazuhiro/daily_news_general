# Strategic watch companion

This is a private intake queue, with no deployment, schedule or schema change on checkout. The current intelligence job remains the sole writer. Rolling back consists of stopping this companion, retaining the local database and reverting the PR. Do not restore the owner's queue from the companion. No tool here alters Notion or sends an email.

## Read path

The scheduled entry point is scripts/run_watch_local.ps1 on the designated host. It launches src.intelligence_watch_local with its own OS lock and read-only client. Under LOCALAPPDATA/CompanyIntelligence/watch, watch-owner.json holds the approved HTTPS URLs and watch-sources.json maps entities, targets, rules, policy, projects, events, general and nikkei to database and source UUIDs. View IDs are invalid. Install feedparser for public feeds. Monitoring-only feeds require Kind=rss, Watch Feed=true, Enabled=false and positive Watch Hours. A simultaneous legacy opt-in fails configuration validation. Links in feeds are never fetched automatically.

The first run scans all articles. Subsequent scans overlap the last successful cursor. Monitor watch-run.json and status_log. Cached settings are diagnostic only. A failed scan must not be used for promotion. Archive watch.db with SQLite backup under the same lock. Its inputs can contain licensed material. Never publish it.

## Business configuration

Entities.Watch accepts T1 through T4, Stop or empty. Keep active status on the template. Name is required. A missing EntityKey falls back to a stable page-based key. Keep this key when filling the field. Parent, JV Partners, Affiliates, Sites and Brands are typed self-relations pointing from the observed entity to the monitored entity. Supply Checked and Evidence for verified associations only. Do not alias a subsidiary. Separate former names can go in Former Names.

Use Watch Enabled for WATCH/ rules only. The old Enabled flag must remain false. Condition is JSON. WATCH/config defines matching tags, priority order, scoring and scheduling. WATCH/term/<id> lists synonyms and WATCH/topic/<id> contains AND groups of alternative tag names. Existing active classification rules supply extra tags. See tests/test_intelligence_watch.py for isolated examples. Monitor priority is independent of article score and project status.

Projects.Watch Entities points to the owners. Each line of Watch Anchors is required. Separate alternatives with a pipe. Optional Watch Headline adds a headline-only condition. Supply asset, site and phase to distinguish concurrent projects. A match indicates a possible follow-up only.

## Boundaries

The default job runs a local batch. An authorized caller may separately pass a screened title map and discover callback to cycle. Never pass unscreened inputs. Budget and request deduplication are enforced by intelligence_budget. The journal retains the analysis as a proposal. New settings re-evaluate the rules. Existing scores should be revalidated if the objective changes.

Only the designated owner may call offer in its critical section after a fresh successful scan and explicit review. Re-read originals before approval. This enqueues a reference, never authorizes automatic confirmation. Use journal.fact only with resolved event and project identifiers. channels separates early signals and unconfirmed records from committed events. capacity requires verified arithmetic, sources and eligible stages. exchange is a read-only projection for future consumers. No publisher or automatic owner handoff is enabled.

## 記事選定と除外監査

09時の読み取り専用処理で watch-owner.json の selection が true かつ本文処理が有効な場合に実行する。従来候補は比較用にも保持し、selection を記事ID別の保存先にする。R01 重点企業、R02 登録・関連企業、R03 重点製品、R04 市場、R05 設備、R06 価格・需給・業績、R07 提携、R08 案件手掛かり、R09 兆候、R10 探索、R11 商流・原料、R12 需要産業。複数一致は順位付けに使う。一般語だけの弱い一致も保持する。設定は WATCH/config の recall（weights、bands、extra）と watch_selection.json。企業、案件、地域、製品を Python に直書きしない。

- 記事の取りこぼし防止を優先。本文未取得、低確度、照合失敗、除外語の出現だけで記事を捨てない。Stop はその企業の監視のみ停止。未設定と区別する。
- 案件の第1アンカー群に拠点などの固有識別子を置く。見出しは加点。事業主体と根拠の段落を確認し、末尾の背景と主題を分ける。EXACT_MATCH も候補であり、正式な書込権限はない。
- 従来の同日同見出しは同一性の証明にならない。検証済み同本文だけを表示上まとめ、各出典を保持。掲載上限、AI費用上限と保存を分ける。外部AI、メール、案件更新には接続しない。
- selection.info に経路・点数内訳・用語・新旧判定・段落・根拠不足と設定版、selection_log に再判定履歴、selection_queue に未処理を記録。記事更新と辞書改版で再評価。selection_sample は媒体群・タイトル文字種・公表月別の抽出と高リスク再検査。抽出確率は random のみ利用する。正解は別途付与。selection.html と期間別HTMLを参照。
- 新規の除外条件では目的、誤検出例、失う記事IDと件数、重要記事への影響、代案、試験結果を変更記録に残す。旧版候補の差分、除外側の抽査、独立評価、単純な方法との比較を実施。pytest の test_watch_selection.py を含む全試験と保存記事の重要回帰試験に失敗した版は配備しない。判定不能は後で再評価し、承認なしにルールへ自動反映しない。
- 09時45分は既存の単一掲載ブロックのみ。週・月は日次を含め集計。保留や同点の内訳はローカル表で確認。未処理時は前の掲載を維持。変更を戻す場合はタスク・実行マニフェストと設定を同一版に戻し、既存の業務DBや過去記事を消さない。


### 継続調査と履歴

watch-owner の platform は selection と本文処理が有効な読み取り専用配備に限る。
従来の candidates は互換記録。新旧の和集合 selection.selected を platform_intake 経由で案件評価、本文読解、履歴へ渡す。
再評価未了行は暫定集計から外し、当日未処理・障害・設定失効時の掲載は止める。過去分だけ未了なら暫定と明記。
本文未検証時は現行の設定で旧抜粋も照合し、抜粋にしかない主体と数量は根拠にしない。
A 新着、B 重点、C 続報、D 過去、E 再試行、F 品質、G 監査の順番を巡回。取得はNotionの既存記事だけ。
朝の上限内で処理し、補助の -Backfill は別承認まで backfill_enabled を設定しない。
日中の補助処理も同じ排他を利用し、掲示せず次回の朝に再判定する。課金処理とは接続しない。

research は既存のレポート内の設定トグルID。箇条書きのブロックIDで同定する。
問い｜語A/別名+語B｜支持方向の語｜反対方向の語｜確認先、または 評価｜記事ID｜分類。
先頭の 停止｜ で調査停止。再開は同じ行を編集。編集は翌回に反映。過去365日の見出しと保存本文を同一行で照合。
支持・反対は語句による仮説検査の入口。報道件数を独立の証拠数や確度に変換しない。
見逃しと誤認の評価は次回再処理へ送り、除外条件は変更しない。
履歴は observation.seen が指定時点以下の最新行を記事ごとに取得し active を確認してから event_record と assertion を結合。
paragraph は本文の1始まり。企業は言及、site_hint は未同定の表記。複数主体の数量、設備の生産能力、報道上の予定を合算しない。
移行前に停止中のタスク状態、二つのマニフェスト、掲載ブロックの署名と SQLite backup の integrity_check を確認。
旧版へ戻す際は前の設定とアクションを対で復元し、新規ローカル履歴を別途保存。資格情報はリポジトリ外。


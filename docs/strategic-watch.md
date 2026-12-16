# Strategic watch companion

This is a private intake queue, with no deployment, schedule or schema change on checkout. The current intelligence job remains the sole writer. Rolling back consists of stopping this companion, retaining the local database and reverting the PR. Do not restore the owner's queue from the companion. No tool here alters Notion or sends an email.

## Read path

Run python -m src.intelligence_watch_run only on the designated host, using the existing writer.json, OS lock and a read-only NOTION_TOKEN. Install feedparser for optional public feeds. The companion expects watch-sources.json under LOCALAPPDATA/CompanyIntelligence, with entities, targets, rules, policy, projects, general and nikkei keys. Each maps to database and source UUIDs. View IDs are invalid. Approved HTTPS feed_hosts belong to the host configuration. Only Enabled RSS targets with Watch Feed and positive Watch Hours opt in. Fetching a link in a feed is never automatic.

The first run scans all articles. Subsequent scans overlap the last successful cursor. Monitor watch-run.json and status_log. Cached settings are diagnostic only. A failed scan must not be used for promotion. Archive watch.db with SQLite backup under the same lock. Its inputs can contain licensed material. Never publish it.

## Business configuration

Entities.Watch accepts T1 through T4, Stop or empty. Keep active status on the template. Name is required. A missing EntityKey falls back to a stable page-based key. Keep this key when filling the field. Parent, JV Partners, Affiliates, Sites and Brands are typed self-relations pointing from the observed entity to the monitored entity. Supply Checked and Evidence for verified associations only. Do not alias a subsidiary. Separate former names can go in Former Names.

Use Watch Enabled for WATCH/ rules only. The old Enabled flag must remain false. Condition is JSON. WATCH/config defines matching tags, priority order, scoring and scheduling. WATCH/term/<id> lists synonyms and WATCH/topic/<id> contains AND groups of alternative tag names. Existing active classification rules supply extra tags. See tests/test_intelligence_watch.py for isolated examples. Monitor priority is independent of article score and project status.

Projects.Watch Entities points to the owners. Each line of Watch Anchors is required. Separate alternatives with a pipe. Optional Watch Headline adds a headline-only condition. Supply asset, site and phase to distinguish concurrent projects. A match indicates a possible follow-up only.

## Boundaries

The default job runs a local batch. An authorized caller may separately pass a screened title map and discover callback to cycle. Never pass unscreened inputs. Budget and request deduplication are enforced by intelligence_budget. The journal retains the analysis as a proposal. New settings re-evaluate the rules. Existing scores should be revalidated if the objective changes.

Only the designated owner may call offer in its critical section after a fresh successful scan and explicit review. Re-read originals before approval. This enqueues a reference, never authorizes automatic confirmation. Use journal.fact only with resolved event and project identifiers. channels separates early signals and unconfirmed records from committed events. capacity requires verified arithmetic, sources and eligible stages. exchange is a read-only projection for future consumers. No publisher or automatic owner handoff is enabled.

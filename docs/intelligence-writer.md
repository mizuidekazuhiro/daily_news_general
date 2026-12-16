# Intelligence writer candidate

This branch is intentionally **proposal-only for project changes**. It is not
a replacement to install over a live task without a cutover decision. Existing
article collection, scoring and mail have separate owners. The Windows
Intelligence job may acknowledge ordinary no-ops and previously linked articles.
The steel collector must not run a second extractor. No validated event category
is enabled. Do not use a production DB to test shadow, backfill or dry-run.

Only the designated Windows account may be provisioned with
`%LOCALAPPDATA%/CompanyIntelligence/writer.json` containing `host` (exact
hostname) and `database` (database ID resolved by the runner). Keep the file
and queue.db on local storage, private to the task identity, outside the portable
scratch tree. No default owner. OS locking serializes processes within that
directory. Never provision a second copy, a second account or a replicated
state directory. This is a single-host deployment boundary, not a distributed
consensus protocol. Revoke the prior integration before failover. CI is denied.
Notion does not offer an atomic compare-and-swap across these pages.

Include src/intelligence_queue.py and src/intelligence_review.py alongside
the existing portable sources. Keep the existing safety, processing and policy
patches. The queue contains article excerpts. Restrict backups and logs.
For offline replay use `python -m scripts.review_intelligence cases.json DIR`.
Input is an array of event, article, case objects. Case fields are body, fact,
entities, projects, history, kind and when. The default budget is zero.
The optional monthly cap applies to one replay directory in UTC, not the
daily pipeline or provider account. A call reserves 12000 micro USD before
dispatch. Never send real articles without authorization. Malformed or
ambiguous results cannot be promoted. A grouping key only detects identical
normalized facts. Semantically similar wording still needs reconciliation.

The writer recovers interrupted claims on restart. After three attempts, examine
technical_error. Compare uncertain intents with the complete remote state,
including paginated relations. A failed readback never authorizes a blind
create. Investigate changed source pages before releasing review/evidence.
Inspect queue_counts and the oldest ready item daily. Back up via Inbox.snapshot
under the OS lock. Restore while stopped and reconcile remote changes since
the snapshot before granting write access. An old inbox alone cannot undo
external writes. Do not restart a prior writer until the new one is fenced.

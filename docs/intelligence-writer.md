# Intelligence writer candidate

The existing Windows Intelligence job owns writes. Keep the collectors, mail and
steel extractor separate. Do not grant the latter write access during validation.
Use writer.json mode LEGACY (default or OFF) for accepted legacy mutations,
SHADOW for the same path with local comparison, REVIEW for an isolated review.db
with no project or source mutations, LIMITED_AUTO for qualified confirmations,
or LIVE for qualified confirmations and independently qualified milestones.
These switches belong to this writer only. INTELLIGENCE_V2_MODE never enables
this writer. SHADOW still writes through the legacy path. Test only with mocks.
No category is enabled by default. Test the exact mode on copies first.

The automatic gate checks an identities map keyed by Insight Key (entity, asset,
page or verified_new, optional aliases and sites), matched evidence, chronology,
and a qualified map keyed by confirmation or event type. A signed-off validation
record must describe version delivery-1, independent samples, errors and sample_size.
A local configuration cannot itself establish evidence. Do not promote this build
to automatic operation based on unit tests. Sensitive events always wait.
Low-score Nikkei follow-ups can match configured entity and site pairs.
Review evidence never supplies an implicit authorization.

Only the designated Windows account may be provisioned with
`%LOCALAPPDATA%/CompanyIntelligence/writer.json` containing `host` (exact
hostname) and `database` (database ID resolved by the runner). Keep the file
and queue.db on local storage, private to the task identity, outside the portable
scratch tree. No default owner. OS locking serializes processes within that
directory. Never provision a second copy, a second account or a replicated
state directory. This is a single-host deployment boundary, not a distributed
consensus protocol. Revoke the prior integration before failover. CI is denied.
Notion does not offer an atomic compare-and-swap across these pages.

Include src/intelligence_{queue,review,identity,budget,delivery,opinion}.py alongside
the existing portable sources. Keep the existing safety, processing and policy
patches. The queue contains article excerpts. Restrict backups and logs.
For offline replay use `python -m scripts.review_intelligence cases.json DIR`.
Input is an array of event, article, case objects. Case fields are body, fact,
entities, projects, history, kind and when. The default budget is zero.
A per-directory allowance is an additional restriction. Paid validation shares
a fixed per-account grant ledger in LOCALAPPDATA/CompanyIntelligenceValidation.
Never delete, copy, move or restart it on another host or account. No date reset.
Only submit public excerpts already checked for sensitive information. A call reserves 12000 micro USD before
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

Delivery uses a local event journal. A decision precedes the Notion mutation.
The project request includes both relation lists and analysis fields. On readback,
acknowledge sources and only then publish a Committed journal event. Never treat
a partial or unknown mutation as a new create. The journal is authoritative for
these reports. There is no dual write to the historical Events DB.
Run scripts/period_report.py with daily, weekly or monthly under the same account,
after a successful export. Reports require a fresh complete snapshot and write no
mail. Inspect runs, reports and delivery in queue.db. The optional capacities map
uses fact_key and requires verified, source, stage, before, after, net, product,
furnace and startup. Unverified data must stay out of totals.

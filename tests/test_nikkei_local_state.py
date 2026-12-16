from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json

import pytest

from src.nikkei_local_state import IssueStore, Receipt, resolve_issue


def test_issue_is_frozen_and_editions_are_separate():
    before = datetime(2099, 1, 1, 14, 59, tzinfo=timezone.utc)
    after = datetime(2099, 1, 1, 15, 1, tzinfo=timezone.utc)
    frozen = resolve_issue('evening', 'auto', before)
    assert frozen == ('evening', '20990101')
    assert resolve_issue('evening', frozen[1], after) == frozen
    assert resolve_issue('morning', frozen[1], after) != frozen
    for value in ['20990230', '../20990101', 'auto-bad']:
        with pytest.raises(ValueError):
            resolve_issue('evening', value, after)


def test_atomic_claim_separates_paper_date_and_edition(tmp_path):
    def claim(i):
        return IssueStore(tmp_path).claim('evening', '20990101', f'run-{i}')['status']
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(claim, range(8)))
    assert results.count('acquired') == 1
    assert results.count('busy') == 7
    assert IssueStore(tmp_path).claim('morning', '20990101', 'morning-run')['status'] == 'acquired'


@pytest.mark.parametrize('delivery', ['sending', 'unknown', 'smtp_accepted'])
def test_uncertain_or_sent_delivery_never_reclaims(tmp_path, delivery):
    store = IssueStore(tmp_path)
    store.claim('evening', '20990101', 'first')
    store.update('evening', '20990101', 'first', delivery=delivery)
    store.release('evening', '20990101', 'first')
    expected = 'already_sent' if delivery == 'smtp_accepted' else 'held'
    assert store.claim('evening', '20990101', 'second')['status'] == expected


def test_generated_checkpoint_resumes_without_regeneration(tmp_path):
    store = IssueStore(tmp_path)
    store.claim('evening', '20990101', 'first')
    store.update('evening', '20990101', 'first', generation='generating')
    store.checkpoint('evening', '20990101', 'first', '<html>synthetic report</html>', {'final_report_gpt_success': True})
    store.release('evening', '20990101', 'first')
    assert store.claim('evening', '20990101', 'second')['generation'] == 'generated'
    html, summary = store.load_checkpoint('evening', '20990101')
    assert 'synthetic report' in html and summary['final_report_gpt_success']


def test_crash_during_generation_holds_even_after_owner_release(tmp_path):
    store = IssueStore(tmp_path)
    store.claim('evening', '20990101', 'first')
    store.update('evening', '20990101', 'first', generation='generating')
    store.release('evening', '20990101', 'first')
    assert store.claim('evening', '20990101', 'second')['status'] == 'held'


def test_receipt_drops_secrets_full_text_and_unbounded_output(tmp_path):
    receipt = Receipt(tmp_path, 'synthetic-run', 'evening', '20990101')
    receipt.output('stdout', 'article_count: 4\nOPENAI_API_KEY=synthetic-secret\ntext: full body\n' * 5000)
    receipt.output('stderr', 'RuntimeError: synthetic-secret\nCookie: synthetic-cookie')
    receipt.event('fetch', 'end', exit_code=1, article_count=4, token='synthetic-secret', body='full body')
    text = '\n'.join(p.read_text(encoding='utf-8') for p in receipt.directory.iterdir())
    assert 'synthetic-secret' not in text and 'synthetic-cookie' not in text and 'full body' not in text
    assert len(text) < 140000
    assert json.loads((receipt.directory / 'receipt.json').read_text(encoding='utf-8'))['issue_date'] == '20990101'

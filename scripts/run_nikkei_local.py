"""Nikkei-only local orchestration; production entry remains behind Coordinator."""
from datetime import datetime
import os
from pathlib import Path
import uuid

from src.nikkei_local_state import IssueStore, Receipt, resolve_issue, SetupError, DeliveryNotAccepted, DeliveryUnknown


# Nikkei's evening edition takes Sundays and Japanese public holidays off.
# Cabinet Office calendar, including substitute holidays, through 2027:
# https://www8.cao.go.jp/chosei/shukujitsu/gaiyou.html
EVENING_HOLIDAYS = frozenset((
    '20260101', '20260112', '20260211', '20260223', '20260320', '20260429',
    '20260503', '20260504', '20260505', '20260506', '20260720', '20260811',
    '20260921', '20260922', '20260923', '20261012', '20261103', '20261123',
    '20270101', '20270111', '20270211', '20270223', '20270321', '20270322',
    '20270429', '20270503', '20270504', '20270505', '20270719', '20270811',
    '20270920', '20270923', '20271011', '20271103', '20271123',
))


def run_issue(edition, target, state, business, *, now=None, stop_after_generation=False, run_id=None):
    edition, date = resolve_issue(edition, target, now)
    run_id = run_id or str(uuid.uuid4())
    store = IssueStore(state)
    receipt = Receipt(state, run_id, edition, date)
    receipt.event('issue', 'start', issue_confirmed=False)
    claim = store.claim(edition, date, run_id)
    if claim['status'] != 'acquired':
        receipt.finish(claim['status'], 0 if claim['status'] in ('already_sent', 'normal_skip') else 20)
        return receipt.value
    result, code, stage = 'failed', 20, 'process'
    try:
        generated = claim['generation'] == 'generated'
        if not generated and edition == 'evening' and (
            date in EVENING_HOLIDAYS or datetime.strptime(date, '%Y%m%d').weekday() == 6
        ):
            store.update(edition, date, run_id, generation='skipped')
            receipt.event('issue', 'end', reason='normal_skip', exit_code=0)
            return finish(receipt, 'normal_skip', 0)
        business.preflight(generated)
        if generated:
            html, summary = store.load_checkpoint(edition, date)
            receipt.event('gpt', 'end', gpt_executed=False, reason='generated')
            receipt.event('report', 'end', report_generated=True, reason='generated')
        else:
            stage = 'pipeline'
            receipt.event(stage, 'start')
            outcome = business.pipeline(receipt, edition, date)
            if outcome.get('skip_reason') in ('edition_mismatch', 'no_articles_for_edition'):
                receipt.event(stage, 'end', reason='publication_not_ready', exit_code=0)
                result, code = 'publication_not_ready', 30
                return finish(receipt, result, code)
            if not outcome.get('confirmed'):
                raise SetupError('issue_mismatch')
            receipt.event('issue', 'end', issue_confirmed=True)
            receipt.event(stage, 'end', exit_code=0, **{k: outcome[k] for k in ('article_count', 'scored_count', 'max_importance_score') if k in outcome})
            stage = 'gpt'
            store.update(edition, date, run_id, generation='generating')
            receipt.event('gpt', 'start')
            html, summary = business.generate(receipt)
            receipt.event('gpt', 'end', gpt_executed=summary.get('gpt_attempt_count', 0) > 0, exit_code=0)
            if summary.get('final_report_skip_reason') == 'no_articles_meet_min_importance_score':
                store.update(edition, date, run_id, generation='skipped')
                result, code = 'no_articles_meet_min_importance_score', 0
                return finish(receipt, result, code)
            if not summary.get('final_report_gpt_success') and not summary.get('fallback_used'):
                raise SetupError('generation_failed')
            store.checkpoint(edition, date, run_id, html, summary)
            receipt.event('report', 'end', report_generated=True, exit_code=0)
        if stop_after_generation:
            return finish(receipt, 'generated', 20)
        stage, acknowledged = 'smtp', False
        receipt.event(stage, 'start')

        def sending():
            # Durable transition immediately before DATA; no automatic recovery from sending.
            store.update(edition, date, run_id, delivery='sending')
            receipt.event('smtp', 'start', reason='smtp_sending')

        def accepted():
            nonlocal acknowledged
            store.update(edition, date, run_id, delivery='smtp_accepted')
            acknowledged = True
            receipt.event('smtp', 'end', smtp_accepted=True, reason='smtp_accepted', exit_code=0)

        business.deliver(html, sending, accepted)
        if not acknowledged:
            raise DeliveryUnknown()
        result, code = 'smtp_accepted', 0
    except DeliveryNotAccepted:
        store.update(edition, date, run_id, delivery='failed')
        receipt.event('smtp', 'end', smtp_accepted=False, reason='smtp_failed', exit_code=20)
        result = 'smtp_failed'
    except DeliveryUnknown:
        store.update(edition, date, run_id, delivery='unknown')
        receipt.event('smtp', 'end', smtp_accepted=False, reason='smtp_unknown', exit_code=20)
        result = 'smtp_unknown'
    except SetupError as exc:
        # Only internal fixed reason codes, never exception messages from external clients.
        result = str(exc) if str(exc) in ('missing_configuration', 'missing_credentials', 'missing_dependency', 'issue_mismatch', 'generation_failed') else 'failed'
        receipt.event(stage, 'end', reason=result, exit_code=code)
    except BaseException as exc:
        result = 'generation_failed' if stage == 'gpt' else 'smtp_unknown' if stage == 'smtp' else 'failed'
        if stage == 'smtp' and acknowledged:
            result, code = 'smtp_accepted', 0
        elif stage == 'smtp':
            store.update(edition, date, run_id, delivery='unknown')
        receipt.output('stderr', type(exc).__name__ + ': [redacted]')
        receipt.event(stage, 'end', reason=result, exit_code=code)
    finally:
        store.release(edition, date, run_id)
    return finish(receipt, result, code)


def finish(receipt, result, code):
    receipt.finish(result, code)
    return receipt.value


def main():
    from src.nikkei_local_business import Business
    state = Path(os.environ.get('NIKKEI_LOCAL_STATE', ''))
    if not state.is_absolute() or not os.environ.get('PORTABLE_GUARD_STATE') or not (state.parent / '.migration-private').is_file():
        print('nikkei_local_setup_required')
        return 10
    edition, date = resolve_issue(os.environ.get('NIKKEI_EDITION'), os.environ.get('PORTABLE_TARGET_DATE') or os.environ.get('NIKKEI_TARGET_DATE'))
    os.environ['NIKKEI_TARGET_DATE'] = date
    result = run_issue(edition, date, state, Business(Path.cwd()), run_id=os.environ.get('NIKKEI_LOCAL_RUN_ID'))
    return result['exit_code']


if __name__ == '__main__':
    raise SystemExit(main())

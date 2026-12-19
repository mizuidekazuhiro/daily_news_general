from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from scripts.run_nikkei_local import run_issue, DeliveryNotAccepted, DeliveryUnknown, SetupError


class FakeBusiness:
    def __init__(self, mode='accepted', skip=False):
        self.mode, self.skip = mode, skip
        self.calls = []

    def preflight(self, generated):
        self.calls.append('preflight')
        if self.mode == 'missing_auth':
            raise SetupError('missing_credentials')

    def pipeline(self, receipt, edition, date):
        self.calls.extend(['extract', 'fetch', 'save', 'score'])
        return {'confirmed': True, 'article_count': 3, 'scored_count': 3, 'max_importance_score': 8}

    def generate(self, receipt):
        self.calls.append('gpt')
        if self.mode == 'generation_error':
            raise RuntimeError('synthetic-secret')
        if self.skip:
            return '', {'final_report_skipped': True, 'final_report_skip_reason': 'no_articles_meet_min_importance_score', 'gpt_attempt_count': 0}
        return '<html>synthetic report</html>', {'final_report_gpt_success': True, 'fallback_used': False, 'gpt_attempt_count': 1}

    def deliver(self, html, sending, accepted):
        if self.mode == 'connect_failed':
            raise DeliveryNotAccepted()
        sending()
        self.calls.append('smtp')
        if self.mode == 'failed':
            raise DeliveryNotAccepted()
        if self.mode == 'unknown':
            raise DeliveryUnknown()
        accepted()


@pytest.mark.parametrize('edition', ['morning', 'evening'])
def test_delivery_once_per_edition_and_issue(tmp_path, edition):
    business = FakeBusiness()
    first = run_issue(edition, '20990101', tmp_path, business)
    second = run_issue(edition, '20990101', tmp_path, business)
    assert first['result'] == 'smtp_accepted' and second['result'] == 'already_sent'
    assert business.calls.count('gpt') == business.calls.count('smtp') == 1


def test_no_qualifying_articles_is_normal_skip_without_smtp(tmp_path):
    business = FakeBusiness(skip=True)
    result = run_issue('evening', '20990101', tmp_path, business)
    assert result['result'] == 'no_articles_meet_min_importance_score' and result['exit_code'] == 0
    assert 'smtp' not in business.calls
    assert any(e.get('gpt_executed') is False for e in result['events'])


@pytest.mark.parametrize('issue_date', ['20261122', '20261123', '20270322'])
def test_evening_skips_sundays_holidays_and_substitute_holidays(tmp_path, issue_date):
    business = FakeBusiness()
    for _ in range(2):
        result = run_issue('evening', issue_date, tmp_path, business)
        assert (result['result'], result['exit_code']) == ('normal_skip', 0)
    assert business.calls == []


@pytest.mark.parametrize('edition,issue_date', [('morning', '20261123'), ('evening', '20261121')])
def test_holiday_morning_and_saturday_evening_are_processed(tmp_path, edition, issue_date):
    business = FakeBusiness()
    assert run_issue(edition, issue_date, tmp_path, business)['result'] == 'smtp_accepted'


def test_resume_after_generation_never_fetches_or_generates_again(tmp_path):
    first = FakeBusiness()
    assert run_issue('morning', '20990101', tmp_path, first, stop_after_generation=True)['result'] == 'generated'
    resumed = FakeBusiness()
    assert run_issue('morning', '20990101', tmp_path, resumed)['result'] == 'smtp_accepted'
    assert resumed.calls == ['preflight', 'smtp']


@pytest.mark.parametrize('mode,result', [('failed', 'smtp_failed'), ('unknown', 'smtp_unknown'), ('connect_failed', 'smtp_failed'), ('missing_auth', 'missing_credentials')])
def test_failures_are_distinct_and_diagnostics_survive(tmp_path, mode, result):
    business = FakeBusiness(mode)
    receipt = run_issue('evening', '20990101', tmp_path, business)
    assert receipt['result'] == result and receipt['exit_code'] != 0
    if mode == 'unknown':
        again = run_issue('evening', '20990101', tmp_path, business)
        assert again['result'] == 'held' and business.calls.count('smtp') == 1


def test_gpt_failure_cannot_automatically_repeat_paid_call(tmp_path):
    business = FakeBusiness('generation_error')
    assert run_issue('evening', '20990101', tmp_path, business)['result'] == 'generation_failed'
    assert run_issue('evening', '20990101', tmp_path, business)['result'] == 'held'
    assert business.calls.count('gpt') == 1


def test_concurrent_workers_do_not_repeat_gpt_or_send(tmp_path):
    entered, release = Event(), Event()
    class Slow(FakeBusiness):
        def generate(self, receipt):
            entered.set()
            assert release.wait(5)
            return super().generate(receipt)
    first, second = Slow(), FakeBusiness()
    with ThreadPoolExecutor(2) as pool:
        pending = pool.submit(run_issue, 'evening', '20990101', tmp_path, first)
        assert entered.wait(5)
        blocked = run_issue('evening', '20990101', tmp_path, second)
        release.set()
        assert pending.result()['result'] == 'smtp_accepted'
    assert blocked['result'] in ('held', 'busy') and not second.calls


def test_error_after_durable_smtp_acceptance_keeps_accepted_result(tmp_path):
    class QuitError(FakeBusiness):
        def deliver(self, html, sending, accepted):
            super().deliver(html, sending, accepted)
            raise OSError('synthetic secret after accepted')
    result = run_issue('evening', '20990101', tmp_path, QuitError())
    assert result['result'] == 'smtp_accepted' and result['exit_code'] == 0
    assert result['events'][-1]['exit_code'] == 0

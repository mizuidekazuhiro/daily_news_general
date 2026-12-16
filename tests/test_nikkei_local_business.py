import importlib.util
import json
import os
from pathlib import Path
import shutil
import smtplib
import ssl
from types import SimpleNamespace

import pytest

from src.nikkei_local_business import Business
from src.nikkei_local_state import Receipt, SetupError
from scripts.run_nikkei_local import run_issue

SOURCE = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize('edition', ['morning', 'evening'])
@pytest.mark.parametrize('qualifying', [True, False])
def test_real_pipeline_and_report_with_only_fake_services(tmp_path, monkeypatch, edition, qualifying):
    work, state = tmp_path / 'work', tmp_path / 'state'
    (work / 'scripts').mkdir(parents=True)
    (work / 'templates').mkdir()
    (work / 'logs').mkdir()
    for name in ['run_nikkei_paper_pipeline.py', 'run_nikkei_final_report.py']:
        shutil.copyfile(SOURCE / 'scripts' / name, work / 'scripts' / name)
    shutil.copyfile(SOURCE / 'templates/nikkei_final_report_email.html', work / 'templates/nikkei_final_report_email.html')
    monkeypatch.chdir(work)
    values = {'MAIL_FROM': 'sender@example.invalid', 'MAIL_TO': 'receiver@example.invalid', 'MAIL_PASSWORD': 'synthetic-password',
              'NOTION_ARTICLE_DB_ID': 'synthetic-db', 'NOTION_RULES_DB_ID': 'synthetic-rules', 'NOTION_TOKEN': 'synthetic-token',
              'NIKKEI_SESSION_STATE_JSON': '{}', 'OPENAI_API_KEY': 'synthetic-key', 'NIKKEI_EDITION': edition,
              'NIKKEI_TARGET_DATE': '20990101', 'NIKKEI_ENABLE_NOTION_SCORE_UPDATE': 'true', 'NIKKEI_ALLOW_FALLBACK_FINAL_REPORT_MAIL': 'false',
              'NIKKEI_REPORT_SELECTION_MODE': 'min_importance_score', 'NIKKEI_MIN_IMPORTANCE_SCORE_FOR_REPORT': '5'}
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    articles = [{'title': f'Synthetic article {i}', 'url': f'https://example.invalid/{i}', 'issue_date': '20990101',
                 'edition': edition, 'importance_score': 8 if qualifying else 0, 'text': 'Synthetic body only.'} for i in range(5)]
    calls = {'article_fetch_mock': 0, 'notion_mock': 0, 'openai_mock': 0, 'smtp_mock': 0}
    report = {'report_title': 'Synthetic briefing', 'today_key_message': 'Synthetic conclusion', 'executive_summary': 'Synthetic summary',
              'integrated_insights': ['Synthetic one', 'Synthetic two', 'Synthetic three'],
              'article_sections': [{'ref_id': f'A{i+1}', 'title': a['title'], 'url': a['url'], 'what_happened': 'Synthetic event'} for i, a in enumerate(articles)], 'watchlist': []}
    def create(**kwargs):
        calls['openai_mock'] += 1
        return SimpleNamespace(output_text=json.dumps(report), status='completed')
    class SMTP:
        def __init__(self, *args, **kwargs):
            pass
        def starttls(self, context):
            assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
        def login(self, *args):
            pass
        def sendmail(self, sender, recipients, message):
            assert sender.endswith('.invalid') and all(x.endswith('.invalid') for x in recipients)
            assert ('2099/01/01' in message) or ('=?utf-8?' in message)
            calls['smtp_mock'] += 1
            return {}
        def quit(self):
            pass
    monkeypatch.setattr(smtplib, 'SMTP', SMTP)
    def write(name, value):
        (work / 'logs' / name).write_text(json.dumps(value), encoding='utf-8')
    def execute(script, receipt, overrides):
        name = Path(script).name
        if name == 'nikkei_extract_issue_links.py':
            write('nikkei_issue_article_links.json', articles)
        elif name == 'nikkei_fetch_articles_full.py':
            calls['article_fetch_mock'] += 1
            write('nikkei_articles_full.json', articles)
            write('nikkei_fetch_summary.json', {'target_count': 5, 'fetch_success_count': 5})
        elif name == 'nikkei_save_articles_to_notion.py':
            calls['notion_mock'] += 1
        elif name == 'nikkei_score_articles.py':
            write('nikkei_articles_scored.json', articles)
            write('nikkei_score_summary.json', {'scored_article_count': 5, 'max_importance_score': 8 if qualifying else 0})
        elif name == 'run_nikkei_final_report.py':
            spec = importlib.util.spec_from_file_location('synthetic_final', work / script)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            monkeypatch.setattr(module, 'OpenAIJsonClient', lambda **kwargs: SimpleNamespace(client=SimpleNamespace(responses=SimpleNamespace(create=create))))
            with monkeypatch.context() as scoped:
                for key, value in overrides.items():
                    scoped.setenv(key, value)
                return module.main()
        return 0
    business = Business(work, executor=execute)
    monkeypatch.setattr(business, 'dependencies', lambda: None)
    first = run_issue(edition, '20990101', state, business)
    again = run_issue(edition, '20990101', state, business)
    assert first['result'] == ('smtp_accepted' if qualifying else 'no_articles_meet_min_importance_score')
    assert calls == {'article_fetch_mock': 1, 'notion_mock': 1, 'openai_mock': int(qualifying), 'smtp_mock': int(qualifying)}
    assert again['result'] in ('already_sent', 'normal_skip')
    if qualifying:
        assert 'cross_article_implications' in json.loads((work / 'logs/nikkei_final_report_gpt_raw.json').read_text(encoding='utf-8'))['parsed_json']
    evidence = os.environ.get('OFFLINE_EVIDENCE_DIR')
    if evidence:
        Path(evidence).mkdir(parents=True, exist_ok=True)
        (Path(evidence) / f'mocks-{edition}-{qualifying}.json').write_text(json.dumps({'issue': '20990101', 'edition': edition, 'result': first['result'], 'calls': calls, 'all_services_replaced': True}), encoding='utf-8')


@pytest.mark.parametrize('key,reason', [('MAIL_TO', 'missing_configuration'), ('MAIL_PASSWORD', 'missing_credentials')])
def test_missing_settings_fail_without_network(tmp_path, monkeypatch, key, reason):
    monkeypatch.setenv('MAIL_TO', 'recipient@example.invalid')
    monkeypatch.setenv('MAIL_FROM', 'sender@example.invalid')
    monkeypatch.setenv('MAIL_PASSWORD', 'synthetic-password')
    monkeypatch.delenv(key)
    with pytest.raises(SetupError, match=reason):
        Business(tmp_path).preflight(True)


def test_missing_dependency_fails_before_launch(tmp_path, monkeypatch):
    monkeypatch.setattr(importlib.util, 'find_spec', lambda name: None)
    with pytest.raises(SetupError, match='missing_dependency'):
        Business(tmp_path).dependencies()


def test_wrong_scored_issue_cannot_call_gpt(tmp_path, monkeypatch):
    (tmp_path / 'logs').mkdir()
    (tmp_path / 'logs/nikkei_articles_scored.json').write_text(json.dumps([{'issue_date': '20990102', 'edition': 'evening'}]), encoding='utf-8')
    monkeypatch.setenv('NIKKEI_EDITION', 'evening')
    monkeypatch.setenv('NIKKEI_TARGET_DATE', '20990101')
    calls = []
    business = Business(tmp_path, executor=lambda *args: calls.append(1))
    with pytest.raises(SetupError, match='issue_mismatch'):
        business.generate(Receipt(tmp_path / 'state', 'mismatch-run', 'evening', '20990101'))
    assert not calls


@pytest.mark.parametrize('mode,expected', [('accepted', 'accepted'), ('partial', 'unknown'), ('rejected', 'failed'), ('timeout', 'unknown'), ('quit_failure', 'accepted')])
def test_real_smtp_adapter_classifies_without_any_connection(tmp_path, monkeypatch, mode, expected):
    from scripts.run_nikkei_local import DeliveryNotAccepted, DeliveryUnknown
    for key, value in {'NIKKEI_EDITION': 'evening', 'NIKKEI_TARGET_DATE': '20990101', 'MAIL_TO': 'recipient@example.invalid', 'MAIL_FROM': 'sender@example.invalid', 'MAIL_PASSWORD': 'synthetic'}.items():
        monkeypatch.setenv(key, value)
    calls = []
    class SMTP:
        def __init__(self, *args, **kwargs):
            calls.append('mock_connect')
        def starttls(self, context):
            assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
        def login(self, *args): pass
        def sendmail(self, *args):
            calls.append('mock_send')
            if mode == 'timeout': raise TimeoutError('synthetic-password')
            if mode == 'rejected': raise smtplib.SMTPRecipientsRefused({})
            return {'synthetic': (550, b'rejected')} if mode == 'partial' else {}
        def quit(self):
            if mode == 'quit_failure': raise OSError('synthetic-password')
    monkeypatch.setattr(smtplib, 'SMTP', SMTP)
    business = Business(tmp_path)
    if expected == 'accepted':
        business.deliver('<html>synthetic</html>', lambda: calls.append('durable_sending'), lambda: calls.append('durable_ack'))
        assert calls[-1] == 'durable_ack'
    else:
        with pytest.raises(DeliveryNotAccepted if expected == 'failed' else DeliveryUnknown):
            business.deliver('<html>synthetic</html>', lambda: calls.append('durable_sending'), lambda: calls.append('durable_ack'))
        assert 'durable_ack' not in calls
    assert calls[:3] == ['mock_connect', 'durable_sending', 'mock_send']

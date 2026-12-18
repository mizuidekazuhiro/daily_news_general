"""Existing Nikkei pipeline adapter. No install, cron, or task mutation on execution."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import smtplib
import ssl
import subprocess
import sys
import threading
import time
from email.mime.text import MIMEText

from src.nikkei_local_state import SetupError, DeliveryNotAccepted, DeliveryUnknown

STAGES = {'nikkei_extract_issue_links.py': 'extract', 'nikkei_fetch_articles_full.py': 'fetch',
          'nikkei_save_articles_to_notion.py': 'save', 'nikkei_score_articles.py': 'score',
          'nikkei_update_notion_scores.py': 'score_update', 'run_nikkei_final_report.py': 'report'}


class Business:
    def __init__(self, root, executor=None):
        self.root = Path(root).resolve()
        self.executor = executor or self.process

    def preflight(self, generated):
        settings = ['MAIL_FROM', 'MAIL_TO']
        auth = ['MAIL_PASSWORD']
        if not generated:
            settings += ['NOTION_ARTICLE_DB_ID', 'NOTION_RULES_DB_ID']
            auth += ['NOTION_TOKEN', 'NIKKEI_SESSION_STATE_JSON']
            if os.environ.get('NIKKEI_ENABLE_FINAL_REPORT_GPT', 'true').lower() == 'true' or os.environ.get('NIKKEI_ENABLE_ARTICLE_GPT_ENRICHMENT', 'false').lower() == 'true':
                auth.append('OPENAI_API_KEY')
        if any(not os.environ.get(key) for key in settings):
            raise SetupError('missing_configuration')
        if any(not os.environ.get(key) for key in auth):
            raise SetupError('missing_credentials')
        if not generated:
            self.dependencies()

    def dependencies(self):
        for name in ('playwright', 'openai', 'requests', 'bs4', 'yaml'):
            if importlib.util.find_spec(name) is None:
                raise SetupError('missing_dependency')
        from playwright.sync_api import sync_playwright
        with sync_playwright() as playwright:
            if not Path(playwright.chromium.executable_path).is_file():
                raise SetupError('missing_dependency')

    def process(self, script, receipt, overrides=None):
        env = {**os.environ, **(overrides or {}), 'PYTHON_DOTENV_DISABLED': '1'}
        remaining = max(1, min(7200, (float(env.get('PORTABLE_DEADLINE_MS', str(time.time() * 1000 + 7200000))) / 1000) - time.time()))
        flags = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
        proc = subprocess.Popen([sys.executable, '-X', 'utf8', script], cwd=self.root, env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding='utf-8', errors='replace', creationflags=flags)
        def drain(pipe, stream):
            while chunk := pipe.read(4096):
                receipt.output(stream, chunk)
            pipe.close()
        threads = [threading.Thread(target=drain, args=(proc.stdout, 'stdout')), threading.Thread(target=drain, args=(proc.stderr, 'stderr'))]
        for thread in threads:
            thread.start()
        try:
            return proc.wait(timeout=remaining)
        except subprocess.TimeoutExpired:
            if os.name == 'nt':
                subprocess.run(['taskkill.exe', '/PID', str(proc.pid), '/T', '/F'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
            else:
                proc.kill()
            proc.wait()
            return 124
        finally:
            for thread in threads:
                thread.join(timeout=5)

    def step(self, args, receipt, overrides=None):
        script = args[-1]
        stage = STAGES.get(Path(script).name)
        if stage is None:
            raise ValueError('unexpected_nikkei_step')
        receipt.event(stage, 'start')
        started = time.monotonic()
        code = self.executor(script, receipt, overrides)
        receipt.event(stage, 'end', exit_code=code)
        if code:
            raise RuntimeError('nikkei_stage_failed')
        return time.monotonic() - started

    def read(self, name, default):
        path = self.root / 'logs' / name
        if not path.exists():
            return default
        if path.stat().st_size > 10 * 1024 * 1024 or path.is_symlink():
            raise ValueError('invalid_stage_artifact')
        return json.loads(path.read_text(encoding='utf-8'))

    def pipeline(self, receipt, edition, date):
        spec = importlib.util.spec_from_file_location('nikkei_local_pipeline', self.root / 'scripts/run_nikkei_paper_pipeline.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.run = lambda args: self.step(args, receipt)
        output = io.StringIO()
        try:
            with contextlib.redirect_stdout(output):
                if module.main():
                    raise RuntimeError('pipeline_failed')
        finally:
            receipt.output('stdout', output.getvalue())
        skip = self.read('nikkei_paper_pipeline_skip.json', {})
        if skip.get('skip_final_report'):
            return {'skip_reason': skip.get('skip_reason')}
        links = self.read('nikkei_issue_article_links.json', [])
        confirmed = bool(links) and all(str(item.get('issue_date')) == date and item.get('edition') == edition for item in links)
        score = self.read('nikkei_score_summary.json', {})
        return {'confirmed': confirmed, 'article_count': len(links), 'scored_count': score.get('scored_article_count', 0), 'max_importance_score': score.get('max_importance_score', 0)}

    def generate(self, receipt):
        edition, date = resolve_mail_issue()
        scored = self.read('nikkei_articles_scored.json', [])
        if any(str(article.get('issue_date')).replace('-', '') != date or article.get('edition') != edition for article in scored):
            raise SetupError('issue_mismatch')
        from src.nikkei_editor import config
        options = {'NIKKEI_SEND_FINAL_REPORT_MAIL': 'false'}
        if config()['enabled']:
            options['NIKKEI_BRIEFING_STAGE'] = 'v2'
        self.step(['scripts/run_nikkei_final_report.py'], receipt, options)
        summary = self.read('nikkei_final_report_summary.json', {})
        if summary.get('final_report_skipped'):
            return '', summary
        path = self.root / 'logs/nikkei_final_report.html'
        if not path.is_file() or path.stat().st_size > 1024 * 1024:
            raise ValueError('report_missing_or_large')
        html = path.read_text(encoding='utf-8')
        for key, value in os.environ.items():
            if any(word in key for word in ('TOKEN', 'PASSWORD', 'API_KEY', 'SESSION_STATE')) and len(value) >= 8 and value in html:
                raise ValueError('sensitive_report_refused')
        reduced = (options.get("NIKKEI_BRIEFING_STAGE")=="v2" and "<!--nikkei-v2-->" in html
                   and summary.get("verified_reduction") is True and summary.get("mode") in ("simple","index"))
        if summary.get('fallback_used') and not reduced and os.environ.get('NIKKEI_ALLOW_FALLBACK_FINAL_REPORT_MAIL', 'false').lower() != 'true':
            raise SetupError('generation_failed')
        return html, summary

    def deliver(self, html, sending, accepted):
        if os.environ.get('NIKKEI_SEND_FINAL_REPORT_MAIL', 'true').lower() != 'true':
            raise SetupError('missing_configuration')
        split = lambda key: list(dict.fromkeys(os.environ.get(key, '').replace('\n', ',').split(',')))
        to = [x.strip() for x in split('MAIL_TO') if x.strip()]
        cc = [x.strip() for x in split('MAIL_CC') if x.strip()]
        bcc = [x.strip() for x in split('MAIL_BCC') if x.strip()]
        recipients = list(dict.fromkeys(to + cc + bcc))
        if not to:
            raise SetupError('missing_configuration')
        edition, date = resolve_mail_issue()
        message = MIMEText(html, 'html', 'utf-8')
        message['Subject'] = f"日経新聞{'朝刊' if edition == 'morning' else '夕刊'}要約｜{date[:4]}/{date[4:6]}/{date[6:]}"
        if '<!--nikkei-v2-->' in html:
            from src.nikkei_editor import config
            from src.nikkei_mail import message as compose_message
            message = compose_message(html, config()['inline_bytes'])
        message['From'], message['To'] = os.environ['MAIL_FROM'], ','.join(to)
        if cc:
            message['Cc'] = ','.join(cc)
        smtp = None
        try:
            try:
                smtp = smtplib.SMTP(os.environ.get('MAIL_HOST', 'smtp.gmail.com'), int(os.environ.get('MAIL_PORT', '587')), timeout=30)
                smtp.starttls(context=ssl.create_default_context())
                smtp.login(os.environ.get('MAIL_USER') or os.environ['MAIL_FROM'], os.environ['MAIL_PASSWORD'])
            except Exception:
                raise DeliveryNotAccepted() from None
            sending()
            try:
                refused = smtp.sendmail(os.environ['MAIL_FROM'], recipients, message.as_string())
            except (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused, smtplib.SMTPDataError):
                raise DeliveryNotAccepted() from None
            except BaseException:
                raise DeliveryUnknown() from None
            if refused:
                raise DeliveryUnknown()
            accepted()  # Persist before QUIT; a failed QUIT cannot erase SMTP acceptance.
        finally:
            if smtp:
                try:
                    smtp.quit()
                except Exception:
                    pass


def resolve_mail_issue():
    from src.nikkei_local_state import resolve_issue
    return resolve_issue(os.environ['NIKKEI_EDITION'], os.environ['NIKKEI_TARGET_DATE'])

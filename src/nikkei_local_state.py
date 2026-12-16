"""Private, bounded receipts and local (not cross-host) issue idempotency."""
from datetime import datetime, timedelta, timezone
import hashlib
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import time

JST = timezone(timedelta(hours=9))
MAX_REPORT_BYTES = 1024 * 1024
MAX_LOG_BYTES = 65536

class SetupError(Exception):
    pass

class DeliveryNotAccepted(Exception):
    pass

class DeliveryUnknown(Exception):
    pass

SAFE_REASONS = {'completed', 'publication_not_ready', 'no_articles_meet_min_importance_score',
                'edition_mismatch', 'no_articles_for_edition', 'smtp_accepted', 'smtp_failed',
                'smtp_unknown', 'smtp_sending', 'already_sent', 'busy', 'held', 'generated', 'failed',
                'missing_configuration', 'missing_credentials', 'missing_dependency',
                'issue_mismatch', 'generation_failed', 'checkpoint_missing', 'checkpoint_expired', 'normal_skip'}


def resolve_issue(edition, target, now=None):
    if edition not in ('morning', 'evening'):
        raise ValueError('invalid_edition')
    value = (target or 'auto').replace('-', '')
    if value == 'auto':
        value = (now or datetime.now(JST)).astimezone(JST).strftime('%Y%m%d')
    if not re.fullmatch(r'\d{8}', value):
        raise ValueError('invalid_issue_date')
    datetime.strptime(value, '%Y%m%d')
    return edition, value


def atomic_json(path, value):
    path = Path(path)
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2)
        handle.flush()
        os.fsync(handle.fileno())
        temporary = handle.name
    os.replace(temporary, path)


class IssueStore:
    """SQLite transactions serialize independent workers. Unknown results never expire."""
    def __init__(self, directory):
        self.directory = Path(directory)
        if self.directory.is_symlink():
            raise ValueError('state_symlink_refused')
        self.directory.mkdir(parents=True, exist_ok=True)
        self.database = self.directory / 'issues.sqlite3'
        if self.database.is_symlink():
            raise ValueError('state_symlink_refused')
        with self.connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS issues (edition TEXT, issue_date TEXT, owner TEXT, generation TEXT NOT NULL DEFAULT \'pending\', delivery TEXT NOT NULL DEFAULT \'pending\', report_hash TEXT, PRIMARY KEY(edition,issue_date))')

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.database, timeout=15)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def claim(self, edition, date, run_id):
        resolve_issue(edition, date)
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('INSERT OR IGNORE INTO issues(edition,issue_date) VALUES(?,?)', (edition, date))
            row = dict(db.execute('SELECT * FROM issues WHERE edition=? AND issue_date=?', (edition, date)).fetchone())
            if row['delivery'] == 'smtp_accepted':
                status = 'already_sent'
            elif row['generation'] == 'skipped':
                status = 'normal_skip'
            elif row['delivery'] in ('sending', 'unknown') or row['generation'] in ('generating', 'unknown'):
                status = 'held'
            elif row['owner']:
                status = 'busy'
            else:
                db.execute('UPDATE issues SET owner=? WHERE edition=? AND issue_date=?', (run_id, edition, date))
                status = 'acquired'
            return {**row, 'status': status}

    def update(self, edition, date, run_id, **fields):
        allowed = {'generation': {'pending', 'generating', 'generated', 'unknown', 'skipped'},
                   'delivery': {'pending', 'sending', 'smtp_accepted', 'failed', 'unknown'}, 'report_hash': None}
        if not fields or any(k not in allowed or (allowed[k] is not None and v not in allowed[k]) for k, v in fields.items()):
            raise ValueError('invalid_transition')
        with self.connect() as db:
            sql = ','.join(f'{key}=?' for key in fields)
            changed = db.execute(f'UPDATE issues SET {sql} WHERE edition=? AND issue_date=? AND owner=?', (*fields.values(), edition, date, run_id))
            if changed.rowcount != 1:
                raise RuntimeError('issue_ownership_lost')

    def release(self, edition, date, run_id):
        with self.connect() as db:
            db.execute('UPDATE issues SET owner=NULL WHERE edition=? AND issue_date=? AND owner=?', (edition, date, run_id))

    def checkpoint_path(self, edition, date):
        resolve_issue(edition, date)
        return self.directory / f'{edition}-{date}.report.json'

    def checkpoint(self, edition, date, run_id, html, summary):
        if len(html.encode('utf-8')) > MAX_REPORT_BYTES:
            raise ValueError('report_too_large')
        if len(list(self.directory.glob('*.report.json'))) >= 128:
            raise ValueError('checkpoint_capacity_reached')
        safe = {key: summary[key] for key in ('final_report_gpt_success', 'fallback_used') if isinstance(summary.get(key), bool)}
        payload = {'edition': edition, 'issue_date': date, 'generated_by': run_id, 'html': html, 'summary': safe, 'expires_at': time.time() + 7 * 86400}
        path = self.checkpoint_path(edition, date)
        if path.is_symlink():
            raise ValueError('checkpoint_symlink_refused')
        atomic_json(path, payload)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        self.update(edition, date, run_id, generation='generated', report_hash=digest)

    def load_checkpoint(self, edition, date):
        path = self.checkpoint_path(edition, date)
        if not path.is_file() or path.is_symlink() or path.stat().st_size > 2 * MAX_REPORT_BYTES:
            raise ValueError('checkpoint_missing')
        with self.connect() as db:
            row = db.execute('SELECT report_hash FROM issues WHERE edition=? AND issue_date=?', (edition, date)).fetchone()
        if not row or hashlib.sha256(path.read_bytes()).hexdigest() != row[0]:
            raise ValueError('checkpoint_missing')
        data = json.loads(path.read_text(encoding='utf-8'))
        if (data['edition'], data['issue_date']) != (edition, date):
            raise ValueError('issue_mismatch')
        if time.time() > data['expires_at']:
            raise ValueError('checkpoint_expired')
        return data['html'], data['summary']


class Receipt:
    def __init__(self, state, run_id, edition, date):
        if not re.fullmatch(r'[A-Za-z0-9-]{1,80}', run_id):
            raise ValueError('invalid_run_id')
        parent = Path(state) / 'receipts'
        parent.mkdir(parents=True, exist_ok=True)
        if parent.is_symlink() or len(list(parent.iterdir())) >= 512:
            raise ValueError('receipt_capacity_or_path_refused')
        self.directory = parent / run_id
        self.directory.mkdir(exist_ok=False)
        self.value = {'schema': 1, 'run_id': run_id, 'edition': edition, 'issue_date': date,
                      'started_at': datetime.now(timezone.utc).isoformat(), 'issue_confirmed': False,
                      'gpt_status': 'not_started', 'report_status': 'not_started', 'smtp_status': 'not_started', 'events': []}
        self.save()

    def save(self):
        atomic_json(self.directory / 'receipt.json', self.value)

    def event(self, stage, phase, **fields):
        if stage not in ('issue', 'extract', 'fetch', 'save', 'score', 'score_update', 'pipeline', 'gpt', 'report', 'smtp', 'process') or phase not in ('start', 'end'):
            raise ValueError('invalid_stage')
        safe = {'at': datetime.now(timezone.utc).isoformat(), 'stage': stage, 'phase': phase}
        for key, value in fields.items():
            if key in ('exit_code', 'article_count', 'scored_count', 'max_importance_score', 'gpt_executed', 'report_generated', 'smtp_accepted', 'issue_confirmed') and isinstance(value, (int, float, bool)):
                safe[key] = value
            elif key in ('reason', 'result') and value in SAFE_REASONS:
                safe[key] = value
        if len(self.value['events']) >= 128:
            raise ValueError('receipt_event_capacity')
        self.value['events'].append(safe)
        if 'issue_confirmed' in safe:
            self.value['issue_confirmed'] = safe['issue_confirmed']
        if stage == 'gpt':
            self.value['gpt_status'] = ('performed' if safe['gpt_executed'] else 'not_performed') if 'gpt_executed' in safe else 'unconfirmed'
        if stage == 'report' and safe.get('report_generated'):
            self.value['report_status'] = 'generated'
        if stage == 'smtp':
            self.value['smtp_status'] = safe.get('reason', 'preparing')
        self.save()

    def finish(self, result, exit_code):
        self.value.update(result=result if result in SAFE_REASONS else 'failed', exit_code=exit_code,
                          finished_at=datetime.now(timezone.utc).isoformat())
        self.save()

    def output(self, stream, raw):
        if stream not in ('stdout', 'stderr'):
            raise ValueError('invalid_stream')
        path = self.directory / (stream + '.log')
        used = path.stat().st_size if path.exists() else 0
        remaining = max(0, MAX_LOG_BYTES - used)
        if not remaining:
            return
        safe = []
        for line in raw[:MAX_LOG_BYTES * 2].splitlines():
            if re.fullmatch(r'(article_count|fetch_success_count|fetch_failed_count|scored_article_count|exit_code|mail_sent|final_report_gpt_success): (\d+|true|false)', line):
                safe.append(line)
            elif stream == 'stderr' and re.match(r'^\w*(?:Error|Exception):', line):
                safe.append(line.split(':', 1)[0] + ': [details redacted]')
            else:
                safe.append('[redacted]')
        with path.open('ab') as handle:
            handle.write(('\n'.join(safe) + '\n').encode('utf-8')[:remaining])

import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
import subprocess

import pytest
import yaml


WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/newspaper_briefing_mail.yml"
JST = timezone(timedelta(hours=9))

GITHUB_FIXTURE = r"""
date() {
  [[ "$TZ" == Asia/Tokyo ]] || return 2
  case "$*" in
    "-d $FIXTURE_CREATED +%F %H %M") printf '%s\n' "$FIXTURE_CREATED_JST" ;;
    "+%F %H") printf '%s\n' "$FIXTURE_NOW_JST" ;;
    *) return 2 ;;
  esac
}
gh() {
  if [[ "$*" == "api repos/fixture/repo/actions/runs/42 --jq .created_at" ]]; then
    printf '%s\n' "$FIXTURE_CREATED"
    return
  fi
  [[ "$1 $2" == "api repos/fixture/repo/actions/artifacts" ]] || return 2
  for option in "$@"; do
    case "$option" in
      name=newspaper-briefing-email-*)
        if [[ "$option" == "name=$FIXTURE_RESERVATION" ]]; then printf '99\n'; fi
        return 0
        ;;
      name=newspaper-briefing-sent-2026-11-30-morning)
        printf '123\n'
        return
        ;;
    esac
  done
  return 2
}
"""


def read_workflow():
    return yaml.load(WORKFLOW.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)


def run_issue_guard(tmp_path, created, now, *, cron="", manual="", send=True, reservation=""):
    script = next(
        step["run"]
        for step in read_workflow()["jobs"]["email"]["steps"]
        if step.get("id") == "issue"
    )
    output = tmp_path / "output"
    created = datetime.fromisoformat(created)
    now = datetime.fromisoformat(now)
    result = subprocess.run(
        ["bash", "-c", GITHUB_FIXTURE + script],
        cwd=tmp_path,
        env={
            **os.environ,
            "GITHUB_REPOSITORY": "fixture/repo",
            "GITHUB_RUN_ID": "42",
            "GITHUB_OUTPUT": output.as_posix(),
            "GITHUB_EVENT_NAME": "workflow_dispatch" if manual else "schedule",
            "SCHEDULE": cron,
            "MANUAL_EDITION": manual,
            "SEND_EMAIL": str(send).lower(),
            "FIXTURE_CREATED": created.isoformat(),
            "FIXTURE_CREATED_JST": created.astimezone(JST).strftime("%F %H %M"),
            "FIXTURE_NOW_JST": now.astimezone(JST).strftime("%F %H"),
            "FIXTURE_RESERVATION": reservation,
        },
        text=True,
        capture_output=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return (
        dict(line.split("=", 1) for line in output.read_text().splitlines()) if output.exists() else {},
        result.stdout,
    )


@pytest.mark.parametrize(
    ("created", "cron", "edition", "cutoff", "morning_run"),
    [
        ("2026-11-29T23:10:00Z", "10 23 * * *", "morning", "08", ""),
        ("2026-11-29T23:40:00Z", "40 9,23 * * *", "morning", "08", ""),
        ("2026-11-30T00:27:00Z", "27 0-8,10-14 * * *", "morning", "08", ""),
        ("2026-11-30T09:10:00Z", "10 9 * * *", "evening", "18", "123"),
        ("2026-11-30T09:40:00Z", "10 23 * * *", "evening", "18", "123"),
    ],
)
def test_scheduled_run_selects_issue_from_creation_time(tmp_path, created, cron, edition, cutoff, morning_run):
    outputs, _ = run_issue_guard(tmp_path, created, created, cron=cron)
    assert outputs == {
        "day": "2026-11-30",
        "edition": edition,
        "cutoff": cutoff,
        "claim": f"newspaper-briefing-email-2026-11-30-{edition}",
        "morning_run": morning_run,
    }


@pytest.mark.parametrize(
    ("created", "now"),
    [
        ("2026-11-29T17:44:47Z", "2026-11-29T17:45:00Z"),
        ("2026-11-29T23:09:00Z", "2026-11-29T23:10:00Z"),
        ("2026-11-30T09:09:00Z", "2026-11-30T09:10:00Z"),
        ("2026-11-29T09:40:00Z", "2026-11-30T09:40:00Z"),
        ("2026-11-30T08:59:00Z", "2026-11-30T09:20:00Z"),
        ("2026-11-30T14:59:00Z", "2026-11-30T15:00:00Z"),
    ],
)
def test_scheduled_run_cannot_roll_into_another_issue(tmp_path, created, now):
    outputs, log = run_issue_guard(tmp_path, created, now, cron="27 0-8,10-14 * * *")
    assert outputs == {}
    assert "outside its delivery window" in log


def test_recovery_run_skips_reserved_issue(tmp_path):
    created = "2026-11-30T00:27:00Z"
    outputs, log = run_issue_guard(
        tmp_path, created, created, cron="27 0-8,10-14 * * *",
        reservation="newspaper-briefing-email-2026-11-30-morning",
    )
    assert outputs == {}
    assert "already has a delivery reservation" in log


def test_manual_preview_preserves_requested_edition_without_reserving(tmp_path):
    created = "2026-11-29T23:05:00Z"
    outputs, _ = run_issue_guard(
        tmp_path, created, created, manual="morning", send=False,
        reservation="newspaper-briefing-email-2026-11-30-morning",
    )
    assert outputs["edition"] == "morning"
    assert outputs["claim"] == ""


def test_manual_run_outside_requested_window_is_skipped(tmp_path):
    created = "2026-11-30T09:40:00Z"
    outputs, log = run_issue_guard(tmp_path, created, created, manual="morning")
    assert outputs == {}
    assert "outside its delivery window" in log


def test_recovery_preserves_nominal_times_and_serial_delivery():
    workflow = read_workflow()
    assert {entry["cron"] for entry in workflow["on"]["schedule"]} == {
        "10 23 * * *",
        "10 9 * * *",
        "40 9,23 * * *",
        "27 0-8,10-14 * * *",
    }
    assert workflow["concurrency"] == {
        "group": "newspaper-briefing-email",
        "cancel-in-progress": "false",
    }

"""One private, non-expiring debit journal for both editions. Units are nanoyen."""

import calendar
import hashlib
import json
import platform
import sqlite3
import uuid
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

JPY = 10**9
CAP = 450 * JPY
JST = timezone(timedelta(hours=9))
LUNA, SOL = "gpt-6-luna", "gpt-6.2-sol"
# USD per billion text tokens, Standard Short, explicit without breakpoints.
RATES = {LUNA: (100, 500), SOL: (2000, 10000)}
BASIS = {
    "as_of": "2026-12-19",
    "usd_jpy": 170,
    "tax_percent": 10,
    "fee_percent": 2,
    "tier": "default",
    "cache": "explicit",
    "rates": RATES,
}


# 170 * 1.10 * 1.02 = 190.74, rounded up.
def cost(model, inputs, outputs):
    if any(type(n) is not int or n < 0 for n in (inputs, outputs)) or inputs > 272000:
        raise ValueError("unsupported_usage")
    a, b = RATES[model]
    return (a * inputs + b * outputs) * 191


def now():
    return datetime.now(JST)


def pack(x):
    return json.dumps(x, sort_keys=True, separators=(",", ":"))


def digest(value):
    return hashlib.sha256(pack(value).encode()).hexdigest()


class Journal:
    def __init__(self, path, clock=now):
        self.path = Path(path).resolve()
        self.clock = clock

    def identity(self):
        return digest([platform.node(), str(self.path), BASIS])

    def initialize(self, month, charges, *, exclusive=False):
        """One-time offline transition. Import reconciled, disjoint IDs in nanoyen.
        Never called by the composer. No migration while another paid lane remains.
        """
        if (
            not exclusive
            or month != self.clock().strftime("%Y-%m")
            or not {"legacy", "tests"} <= charges.keys()
            or any(not k or type(v) is not int or v < 0 for k, v in charges.items())
        ):
            raise ValueError("unreconciled")
        self._create(month, charges)

    def initialize_frozen(self, month, *, exclusive=False):
        """Opt into index-only delivery when pre-cutover costs are unknown.

        No assumed spend or spendable balance. Only a later JST month can
        make new reservations, even on a restart or near midnight.
        """
        if exclusive is not True or month != self.clock().astimezone(JST).strftime(
            "%Y-%m"
        ):
            raise ValueError("unreconciled")
        self._create(month, None)

    def _create(self, month, charges):
        data = {
            "host": self.identity(),
            "start": month,
            "imports": charges,
            "months": {},
            "halt": False,
        }
        # Never replace a live ledger, even with the same migration inputs.
        self.path.touch(exist_ok=False)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                "create table ledger (id integer primary key check(id=1), value text, checksum text)"
            )
            db.execute("insert into ledger values(1,?,?)", (pack(data), digest(data)))

    @contextmanager
    def transaction(self):
        with (
            closing(
                sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True, timeout=10)
            ) as db,
            db,
        ):
            db.execute("pragma synchronous=FULL")
            db.execute("begin immediate")
            raw, sha = db.execute(
                "select value,checksum from ledger where id=1"
            ).fetchone()
            data = json.loads(raw)
            dt = self.clock().astimezone(JST)
            key = dt.strftime("%Y-%m")
            if (
                sha != digest(data)
                or data["host"] != self.identity()
                or data["halt"]
                or key < max(data["months"], default=data["start"])
            ):
                raise ValueError("untrusted_journal")
            m = data["months"].setdefault(
                key,
                {
                    "paid": sum(data["imports"].values())
                    if key == data["start"] and data["imports"] is not None
                    else 0,
                    "holds": {},
                    "articles": 0,
                },
            )
            if key == data["start"] and data["imports"] is None:
                m["frozen"] = "transition_day" not in m
                if not m["frozen"]:
                    day = m["transition_day"]
                    if type(day) is not int or not 1 <= day <= dt.day:
                        raise ValueError("invalid_transition")
                    days = calendar.monthrange(dt.year, dt.month)[1]
                    limit = self._prorated_cap(days, day)
                    if m["prior_reserve"] != CAP - limit:
                        raise ValueError("invalid_transition")

            yield data, m, key, dt
            db.execute(
                "update ledger set value=?,checksum=? where id=1",
                (pack(data), digest(data)),
            )

    def enable_prorated_transition(self, month, *, authorized=False):
        """One operator action on a frozen ledger. Never reset any spend or holds."""
        with self.transaction() as (data, m, key, dt):
            if (
                authorized is not True
                or month != key
                or key != data["start"]
                or data["imports"] is not None
                or not m.get("frozen")
                or m["paid"]
                or m["articles"]
                or m["holds"]
            ):
                raise ValueError("transition_not_allowed")
            days = calendar.monthrange(dt.year, dt.month)[1]
            allowance = self._prorated_cap(days, dt.day)
            m.update(
                transition_day=dt.day,
                prior_reserve=CAP - allowance,
                frozen=False,
                approved_at=dt.isoformat(),
            )

    @staticmethod
    def _prorated_cap(days, day):
        return 400 * (days - day + 1) // days * JPY

    @staticmethod
    def _article_target(m, days):
        return 4600 * (days - m.get("transition_day", 1) + 1) // days

    def reserve(self, model, plans, *, articles=0):
        """Reserve every outstanding Luna batch together, or just one bounded Sol."""
        with self.transaction() as (_, m, key, dt):
            days = calendar.monthrange(dt.year, dt.month)[1]
            if m.get("frozen"):
                return [], "issue_budget"
            if dt.day == days and dt.hour == 23 and dt.minute >= 50:
                return [], "month_boundary"
            available = (
                CAP - m.get("prior_reserve", 0) - m["paid"] - sum(m["holds"].values())
            )
            if model == SOL:
                if len(plans) != 1:
                    raise ValueError("one_issue_only")
                # Keep the rest of the month's expected screens, including tonight.
                left = max(
                    self._article_target(m, days) - m["articles"],
                    (days - dt.day)
                    * max(
                        150, m["articles"] // (dt.day - m.get("transition_day", 1) + 1)
                    )
                    + (100 if dt.hour < 14 else 0),
                )
                m["future"] = left * cost(LUNA, 1000, 160)
                # Leave room for a full next issue's conservative input/response
                # reservation, not only its expected final charge.
                if left:
                    m["future"] += max(
                        m.get("peak_hold", 0) - m.get("peak_expected", 0), 12 * JPY
                    )
                available -= m["future"]
            holds = []
            for inputs, limit in plans:
                possible = (available - cost(model, inputs, 0)) // cost(model, 0, 1)
                if possible < (min(750, limit) if model == SOL else limit):
                    return [], "luna_floor" if model == SOL else "issue_budget"
                output = min(limit, possible)
                amount = cost(model, inputs, output)
                available -= amount
                holds.append((key, uuid.uuid4().hex, model, inputs, output, amount))
            for h in holds:
                m["holds"][h[1]] = h[-1]
            if model == LUNA and sum(h[-1] for h in holds) > m.get("peak_hold", 0):
                m.update(
                    peak_hold=sum(h[-1] for h in holds),
                    peak_expected=articles * cost(LUNA, 1000, 160),
                )
            m["articles"] += articles
            return holds, ""

    def authorize(self, h):
        with self.transaction() as (_, m, key, dt):
            if (
                m.get("frozen")
                or key != h[0]
                or m["holds"].get(h[1]) != h[-1]
                or (
                    dt.day == calendar.monthrange(dt.year, dt.month)[1]
                    and dt.hour == 23
                    and dt.minute >= 55
                )
            ):
                raise ValueError("expired_reservation")
            if h[1] in m.setdefault("sent", []):
                raise ValueError("already_sent")
            m["sent"].append(h[1])

    def settle(self, h, inputs, outputs, *, standard=True):
        with self.transaction() as (data, m, key, _):
            if not standard or key != h[0] or inputs > h[3] or outputs > h[4]:
                data["halt"] = True
            else:
                amount = cost(h[2], inputs, outputs)
                if h[1] not in m["sent"] or m["holds"].pop(h[1]) != h[-1]:
                    raise ValueError("bad_hold")
                m["sent"].remove(h[1])
                m["paid"] += amount
                return amount
        raise ValueError("billing_mismatch")

    def snapshot(self):
        with self.transaction() as (_, m, key, dt):
            if m.get("frozen"):
                return {
                    "month": key,
                    "spent": None,
                    "reserved": CAP / JPY,
                    "remaining": 0,
                    "projected": None,
                    "basis": BASIS,
                    "cap": CAP / JPY,
                    "reason": "unreconciled_transition_month",
                }
            provision = m.get("prior_reserve", 0)
            pending = sum(m["holds"].values()) + provision
            used = m["paid"] + pending
            days = calendar.monthrange(dt.year, dt.month)[1]
            future = m.get(
                "future",
                max(0, self._article_target(m, days) - m["articles"])
                * cost(LUNA, 1000, 160),
            )
            return {
                "month": key,
                "spent": None if provision else m["paid"] / JPY,
                "tracked_spend": m["paid"] / JPY,
                "prior_reserve": provision / JPY,
                "new_limit": (CAP - provision) / JPY,
                "reason": "authorized_prorated_transition" if provision else "",
                "reserved": pending / JPY,
                "remaining": max(0, CAP - used) / JPY,
                "luna_floor": future / JPY,
                "projection_scope": "post_cutover" if provision else "month",
                "projected": (
                    used
                    - provision
                    + future
                    + (days - dt.day) * 47 * cost(SOL, 6000, 1500) / days
                )
                / JPY,
                "basis": BASIS,
                "cap": CAP / JPY,
            }

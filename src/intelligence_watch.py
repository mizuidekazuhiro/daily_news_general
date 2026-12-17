"""Multi-route screening. Nothing here grants a project mutation or a paid call."""
from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
import re

from src.intelligence_identity import normalize
from src.intelligence_watch_settings import DIMENSIONS, TIERS, key_for, split, terms


class Lexicon:
    """Literal rather than user-provided regex. Retain nested product tags."""
    def __init__(self, rows):
        self.lookup = defaultdict(set)
        for k, words in rows.items():
            for w in words:
                if w.strip():
                    self.lookup[normalize(w)].add(k)
        self.tree = {}
        for word in self.lookup:
            node = self.tree
            for ch in word:
                node = node.setdefault(ch, {})
            node[None] = word

    def positions(self, text):
        def ascii_word(ch):
            return ch.isascii() and ch.isalnum()
        for i, ch in enumerate(text):
            node = self.tree.get(ch)
            if not node or i and ascii_word(ch) and ascii_word(text[i-1]):
                continue
            j = i+1
            while node:
                if None in node and (j == len(text) or not ascii_word(text[j-1]) or not ascii_word(text[j])):
                    yield i, j, node[None]
                if j >= len(text):
                    break
                node = node.get(text[j])
                j += 1

    def hits(self, text):
        return (word for _, _, word in self.positions(text))

    def entities(self, text):
        hits = list(self.positions(text))
        return {k for i, j, word in hits if not any(
            a <= i and b >= j and (a, b) != (i, j) for a, b, _ in hits) for k in self.lookup[word]}

    def find(self, text):
        return {tag for word in self.hits(text) for tag in self.lookup[word]}


def article(row, source, body=None):
    title = row.get("Title") or row.get("Name") or ""
    text = body or row.get("BodyPreview") or row.get("Summary") or ""
    return dict(id=row["id"], source=source, title=title, text=text,
                coverage="excerpt" if body else "preview" if text else "title",
                published=(row.get("Issue Date") or row.get("PublishedAt") or "")[:10],
                seen=row["created"], edited=row.get("edited"),
                score=row.get("Importance Score", row.get("ImportanceScore")),
                processed=bool(row.get("Intelligence Processed")))


def alternatives(text):
    """Keep thousands separators inside evidence, never accept a truncated amount."""
    return [s.strip() for s in re.split(r"[|\n、]|(?<!\d),|,(?!\d{3}(?!\d))", text or "") if s.strip()]


def project_index(rows):
    """Only explicit site/equipment/phase anchors can select an existing project."""
    result = {}
    for row in rows:
        if row["id"] in result:
            raise ValueError("Duplicate project")
        result[row["id"]] = dict(key=row["Insight Key"], name=row["Insight"], status=row["Status"],
            entities=set(row.get("Watch Entities", [])), since=row.get("created", "")[:10],
            anchors=[alternatives(group) for group in (row.get("Watch Anchors") or "").splitlines() if group.strip()],
            headline=alternatives(row.get("Watch Headline")), facts=row.get("Key Facts", ""),
            updated=row.get("Last Updated"))
    return result


class Monitor:
    def __init__(self, cfg, projects):
        self.cfg, self.c, self.projects = cfg, cfg.values, projects
        self.rules = cfg.rules
        self.tags = Lexicon(cfg.patterns)
        self.positive = Lexicon({i: split(r["Keywords"]) for i, r in enumerate(self.rules)})
        self.negative = Lexicon({i: split(r.get("NegativeKeywords")) for i, r in enumerate(self.rules)})
        self.names = Lexicon({k: terms(x) for k, x in cfg.people.items()})
        self.asset = Lexicon({(k, n): words for k, p in projects.items() for n, words in enumerate(p["anchors"])})
        self.headline = Lexicon({k: p["headline"] for k, p in projects.items()})
        self.by_entity = defaultdict(set)
        for k, p in projects.items():
            for entity in p["entities"]:
                self.by_entity[entity].add(k)
        self.known = {normalize(s) for x in cfg.people.values() for s in terms(x)}

    def route(self, a, as_of, opinion=None):
        c = self.c
        title, body = normalize(a["title"]), normalize(a.get("text") or "")
        text = title + " " + body
        names = self.names.entities(text)
        direct = set(names) - self.cfg.paused
        related = set()
        for child, parent, kind, checked, evidence in self.cfg.links:
            if child in direct and checked and checked <= as_of and evidence and parent not in self.cfg.paused:
                related.add(parent)
        tags = self.tags.find(text)
        adjustment = 0
        title_tags = self.tags.find(title)
        title_names = self.names.entities(title)
        title_owners = title_names | {p for child, p, _, checked, source in self.cfg.links
                                      if child in title_names and checked and checked <= as_of and source}
        # An unambiguous alias carries the same importance as the canonical name.
        # Never extend an issuer weight to a relation or to a conflicted name.
        expanded = {"title": set(), "body": set(), "both": set()}
        for k in direct:
            row = self.cfg.people[k]
            if any(normalize(word) in self.cfg.conflicts for word in terms(row)):
                continue
            for field, present in (("title", k in title_names), ("body", k in self.names.entities(body)),
                                   ("both", True)):
                if present:
                    expanded[field].update(self.positive.find(normalize(row["Name"])))
        for field, part in (("title", title), ("body", body), ("both", text)):
            alias_hits = {i for i in expanded[field] if self.rules[i].get("RuleType") == "importance"}
            hits = (self.positive.find(part) | alias_hits) - self.negative.find(part)
            for i in hits:
                row = self.rules[i]
                if (row.get("MatchField") or "both") == field:
                    tags.add(row["TagName"])
                    if row.get("RuleType") == "importance":
                        adjustment += row["Weight"] or 0
        topics = [k for k, groups in self.cfg.topics.items() if all(tags.intersection(g) for g in groups)]
        eligible = {k for name in direct for k in self.by_entity[name]
                    if self.projects[k]["since"] <= as_of and self.projects[k]["status"] == c["tracking"]}
        anchors = self.asset.find(text)
        ranked = sorted(((sum((k, i) in anchors for i in range(len(self.projects[k]["anchors"]))), k)
                         for k in eligible), reverse=True)
        headline_checks = self.headline.find(title)
        linked = [k for n, k in ranked if n and n == len(self.projects[k]["anchors"])
                  and (not self.projects[k]["headline"] or k in headline_checks)]
        stages = [stage for stage in c["stage_order"] if c["stages"][stage] in tags]
        early = bool(tags.intersection(c["early"])) and not any(x in c["firm_stages"] for x in stages)
        material = bool(tags.intersection(c["material"]))
        evidence = bool(tags.intersection(c["evidence"]) or linked)
        excluded = bool(tags.intersection(c["exclude"]))
        conflict = any(word in self.cfg.conflicts for word in self.names.hits(text)) if names else False
        manual = {self.cfg.people[k].get("Watch") for k in (direct | related)}
        paths = set(TIERS).intersection(manual)
        reasons = sorted(direct) + ["related:" + k for k in sorted(related)] + topics
        if topics:
            paths.add("T2")
        context = c.get("signal_context")
        concrete = evidence and (not context or bool(tags.intersection(context)) or bool(linked))
        if early and concrete:
            paths.add("T4")
            reasons.append("early")
        sampled = int(key_for(a["id"])[:12], 16) % 10000 < c["explore_percent"] * 100
        discovery = (material and evidence and not direct) or sampled
        if discovery:
            paths.add("T3")
            reasons.append("sample" if sampled else "open_candidate")
        points, novel = None, False
        if opinion is not None:
            values = opinion["ratings"]
            if set(values) != set(DIMENSIONS) or any(type(x) not in (float, int) or not 0 <= x <= 1
                                                     for x in values.values()):
                raise ValueError("Invalid discovery evidence")
            points = round(sum(values[k] * c["weights"][k] for k in values), 5)
            name = normalize(opinion["entity"])
            quote = normalize(opinion["quote"])
            novel = bool(name and name not in self.known and not self.cfg.index.resolve(name)
                         and quote and quote in text and name in text and opinion["specific"]
                         and points >= c["cutoff"] and not excluded)
            if novel:
                paths.add("T3")
                reasons.append("discovery")
        if linked:
            reasons.append("followup")
            if not paths:
                paths.add(c["followup_route"])
        if names and not direct:
            paths.clear()
            reasons = ["stopped"]
            novel = False
        ordered = [t for t in c["order"] if t in paths]
        primary = next((t for t in ordered if t in manual), ordered[0] if ordered else None)
        flag = next((k for k in c["importance_order"] if c["importance"][k] in tags), c["otherwise"])
        substantive = material and (evidence or topics or linked or direct)
        incidental = ("T1" in paths and not linked and not any(
            self.cfg.people[k].get("Watch") == "T1" for k in title_owners if k in direct | related))
        if names and not direct:
            decision = "outside"
        elif conflict or len(linked) > 1 or (excluded and "T1" in paths):
            decision = "check_identity"
        elif not paths:
            decision = "outside"
        elif incidental and not topics:
            decision = "mention"
        elif title_tags.intersection(c.get("quiet", [])) and not linked and not topics:
            decision = "mention"
        elif excluded and not linked:
            decision = "explore" if sampled else "suppressed"
        elif "T4" in paths and early and concrete:
            decision = "signal"
        elif novel:
            decision = "discovery"
        elif linked or substantive or topics:
            decision = "analyze"
        elif "T1" in paths:
            decision = "mention"
        else:
            decision = "explore" if sampled else "mention"
        if incidental:
            reasons.append("body_only")
        if decision in ("outside", "suppressed", "mention", "check_identity"):
            flag = c["otherwise"]
        return dict(article=a["id"], as_of=as_of, primary=primary, paths=ordered,
                    reasons=reasons or ["no_conditions"], tags=sorted(tags), entities=sorted(direct),
                    related=sorted(related), decision=decision, score_delta=adjustment,
                    importance=flag, stage=stages[0] if stages else None, early=early,
                    candidates=[k for n, k in ranked[:c["shortlist"]]], links=linked,
                    notify=bool(not incidental and flag in c["notify"] and decision in ("analyze", "discovery") and not early),
                    discovery_score=points, discovery=novel, version=self.cfg.version,
                    next_check=str(date.fromisoformat(as_of) + timedelta(days=c["days"][primary])) if primary else None)

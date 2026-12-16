"""Exact aliases with nested-company suppression; affiliations never imply identity."""
import re
import unicodedata
from collections import defaultdict


def normalize(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


class EntityIndex:
    def __init__(self, rows):
        self.by_alias = defaultdict(set)
        for entity, aliases in rows.items():
            for alias in aliases:
                key = normalize(alias)
                if len(key) >= 2:
                    self.by_alias[key].add(entity)
        self.patterns = [(re.compile((r"(?<![a-z0-9])" if key[0].isascii() else "") +
                                     re.escape(key) + (r"(?![a-z0-9])" if key[-1].isascii() else "")), ids)
                         for key, ids in self.by_alias.items()]

    def resolve(self, text):
        source = normalize(text)
        hits = [(m.start(), m.end(), ids) for pattern, ids in self.patterns for m in pattern.finditer(source)]
        return sorted(set(entity for start, end, ids in hits
                          if not any(a <= start and b >= end and (a, b) != (start, end) for a, b, _ in hits)
                          for entity in ids))


def related(title, projects):
    """Admit low-scored follow-ups only with independent company and site anchors."""
    text = normalize(title)
    return [key for key, company, site in projects
            if any(normalize(s) in text for s in company if len(s.strip()) >= 3)
            and any(normalize(t) in text for t in site if len(t.strip()) >= 3)]

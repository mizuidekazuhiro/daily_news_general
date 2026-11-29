
"""Run the ordinary mail preview with invented input and the configured OpenAI model."""
from collections import Counter
from dataclasses import replace
from datetime import timedelta
import json
import os
from pathlib import Path
from tempfile import gettempdir
from time import perf_counter
from unittest.mock import patch
from urllib.parse import urlsplit

from src.newspaper_briefing import __main__ as cli, feeds, publication
from src.newspaper_briefing.policy import Grant
from src.openai_json_client import OpenAIJsonClient


OUT = Path(os.getenv("RUNNER_TEMP", gettempdir())) / "newspaper-briefing-readiness"
END = feeds.timestamp("2026-11-24T08:00:00+09:00")
TITLE_PAIRS = {
    "asahi": "青葉市の港南研究所、湾で新種の海藻を発見",
    "nikkei": "海藻の新種を確認 港南研究所が発表 青葉市",
    "kobe": "青葉市 港南研究所で新種のトンボを報告",
}


def licensed_input():
    settings = feeds.load_settings(cli.ROOT / "config/newspaper_briefing.json")
    settings = replace(settings, publishers={
        key: replace(item, allow_distribution=True, allow_ai=True) for key, item in settings.publishers.items()
    })
    routes = {}
    for publisher in settings.publishers:
        route = settings.feeds[f"{publisher}-search"]
        routes[publisher] = route
        settings.grants[("headline", route.id)] = Grant(
            kind="headline", id=route.id, url=route.url, checked_on=END.date().isoformat(),
            basis_urls=["https://example.invalid/consent"],
            constraints="架空データの実モデル検証",
            permissions=dict(acquire=True, save=True, ai=True, email=True),
        )
    settings.grants[("primary", "fixture-local")] = Grant(
        kind="primary", id="fixture-local", url="https://example.invalid/local/rss.xml", name="架空自治体",
        ref_prefix="https://example.invalid/local/", checked_on=END.date().isoformat(),
        basis_urls=["https://example.invalid/consent"], constraints="架空データのローカル掲載",
        permissions=dict(acquire=True, save=True, ai=False, email=True),
    )

    def item(key, slug, title, minutes=30):
        p = settings.publishers[key]
        link = f"https://{p.hosts[0]}/__newspaper_briefing_readiness__/{slug}"
        at = END - timedelta(minutes=minutes)
        return feeds.Observation(routes[key].id, key, p.name, p.hosts[0], title, link, link, slug,
                                 END, at, "fixture", reporting_group=p.reporting_group)

    records = [item(key, f"study-{key}", title) for key, title in TITLE_PAIRS.items()]
    emergency = item("kahoku", "water", "青葉県で大規模断水、2万人に影響 緊急対策本部を設置")
    records.append(emergency)
    records.append(item("yomiuri", "road-a", "白波県朝浜町の県道で車12台の玉突き事故、10人がけが"))
    records.append(item("chunichi", "road-b", "白波県朝浜町で12台多重事故、10人負傷"))
    records.append(item("asahi", "article-pr", "全国の給付金ランキングを発表（PR TIMES）"))
    # The distinct local reports fill the normal publication and editorial batches.
    domains = list(settings.publishers)
    for number in range(1, 1111):
        key = domains[number % len(domains)]
        headline = f"観測資料 第{number:04d}号"
        if 1001 <= number <= 1020:
            headline = f"北岸合同委員会が第{number}号議案を公表 港湾施設の整備に向けた検討"
        records.append(item(key, f"record-{number}", headline, 40 + number % 120))
    received = Counter(record.feed for record in records)
    results = [feeds.FeedResult(feed.id, END, received=received[feed.id]) for feed in routes.values()]
    doc = {
        "source": "fixture-local", "link": "https://example.invalid/local/water",
        "issued_at": emergency.published_at.isoformat(), "match": {"article_url": emergency.link},
        "facts": [
            {"field": "発表内容", "value": "青葉県は水道管の破損を発表"},
            {"field": "対象範囲", "value": "架空の青葉町と港水町"},
            {"field": "影響", "value": "2万人に断水の影響"},
            {"field": "次の予定", "value": "11月24日正午に県が復旧状況を公表予定"},
        ],
    }
    return settings, feeds.Capture(END, results, records), doc


def verify():
    if not os.getenv("NEWSPAPER_BRIEFING_OPENAI_API_KEY") or not os.getenv("NEWSPAPER_BRIEFING_OPENAI_MODEL"):
        raise SystemExit("Configured OpenAI key/model are required in the isolated environment.")
    settings, capture, document = licensed_input()
    phases = Counter()
    usage = Counter()
    delay = Counter()
    validations = Counter()
    model_call = OpenAIJsonClient.generate_structured_json

    def no_delivery(*args, **kwargs):
        raise AssertionError("Unexpected delivery or data fetch")

    def observe(client, **kwargs):
        endpoint = urlsplit(str(client.client.base_url))
        if (endpoint.scheme, endpoint.netloc, endpoint.path.rstrip("/")) != ("https", "api.openai.com", "/v1"):
            raise AssertionError("Unexpected OpenAI base URL")
        phase = next(iter(kwargs["schema"]["properties"]))
        phases[phase] += 1
        create = client.client.responses.create

        def measure(*args, **options):
            usage["requests"] += 1
            response = create(*args, **options)
            metadata = getattr(response, "usage", None)
            usage["input_tokens"] += getattr(metadata, "input_tokens", 0) or 0
            usage["output_tokens"] += getattr(metadata, "output_tokens", 0) or 0
            return response

        assert "架空の青葉町と港水町" not in kwargs["user_prompt"]
        started = perf_counter()
        try:
            with patch.object(client.client.responses, "create", measure):
                return model_call(client, **kwargs)
        finally:
            delay[phase] += perf_counter() - started
            diagnostic = kwargs["diagnostics_path"]
            if diagnostic.is_file():
                value = json.loads(diagnostic.read_text(encoding="utf-8"))
                for attempt in value.get("attempts", []):
                    if attempt.get("validation_errors"):
                        validations[phase] += 1

    started = perf_counter()
    with (
        patch.object(cli, "load_settings", return_value=settings),
        patch.object(cli, "collect", return_value=capture),
        patch.object(publication, "collect_publication", return_value={"sources": [], "documents": [document]}),
        patch.object(cli, "deliver", side_effect=no_delivery),
        patch.object(publication, "deliver", side_effect=no_delivery),
        patch("smtplib.SMTP", side_effect=no_delivery),
        patch("smtplib.SMTP_SSL", side_effect=no_delivery),
        patch("requests.sessions.Session.request", side_effect=no_delivery),
        patch.object(OpenAIJsonClient, "generate_structured_json", observe),
    ):
        result = cli.main(["--preview", "--publication-mail", "--ai", "--edition", "morning",
                           "--as-of", END.isoformat(), "--output-dir", str(OUT)])
    if result:
        raise SystemExit(result)

    folder = OUT / "2026-11-24/morning/080000"
    diagnostic = json.loads((folder / "diagnostics.json").read_text(encoding="utf-8"))
    report = json.loads((folder / "delivery/report.json").read_text(encoding="utf-8"))
    ranked = json.loads((folder / "ranking.json").read_text(encoding="utf-8"))
    primary_present = any(ref["route"] == "fixture-local" for story in report["stories"]
                          for block in story.get("summary", {}).get("sections", {}).values() for ref in block["sources"])
    coverage = {
        "articles": report["article_count"], "media": report["coverage"]["available"],
        "events": len(ranked), "published": len(report["stories"]),
        "primary_used": primary_present,
        "promotion_published": any("PR TIMES" in story["title"] for story in report["stories"]),
        "delivery": report["delivery"],
    }
    record = {
        "status": {"matching": diagnostic["event_matching_ai"]["state"],
                   "editorial": diagnostic["editorial"]["review"]["state"], "summary": report["ai_state"]},
        "reviewed": {"pairs": diagnostic["event_matching_ai"]["reviewed"],
                     "editorial": diagnostic["editorial"]["review"]["reviewed"]},
        "requests": dict(phases), "usage": dict(usage), "validation_failures": dict(validations),
        "seconds": round(perf_counter() - started, 2), "seconds_by_phase": {k: round(v, 2) for k, v in delay.items()},
        "coverage": coverage,
    }
    cli.write_json(OUT / "result.json", record)
    assert set(phases) == {"decisions", "assessments", "stories"}, record
    assert set(record["status"].values()) == {"ok"}, record
    assert coverage["articles"] >= 1110 and coverage["media"] == 19 and coverage["published"] == 30, record
    assert all(item["state"] == "preview" for item in coverage["delivery"].values()), record
    assert coverage["primary_used"] and not coverage["promotion_published"], record
    assert record["seconds"] < 15 * 60, record


if __name__ == "__main__":
    verify()

from collections import Counter, defaultdict
import csv
from datetime import timedelta
from importlib.resources import files
import json
from pathlib import Path

import pandas as pd

from .extract import AUTOMATION, PLATFORMS, VIDEO, deduplicate, platform, title_key
from .models import Signal, Technology, Webinar, domain
from .pipeline import read_csv

ACTIVITY = ["webinars_365d", "webinars_90d", "webinars_180d", "upcoming_webinars", "evidence_completeness"]
COMPANY_FIELDS = [
    "activity_rank", "opportunity_rank", "cohort", "subvertical", "company", "domain", "source_url",
    "employee_count", "employee_source_url", "size_segment", "research_status", "pages_researched",
    "last_researched", "count_basis", "webinars_90d", "webinars_180d", "webinars_365d",
    "upcoming_webinars", "verified_webinars", "undated_webinars", "monthly_frequency", "most_recent_webinar",
    "distinct_series_365d", "frequency_trend", "percent_on_demand", "percent_embedded", "volume_segment",
    "webinar_platforms", "inferred_hosting_platforms", "automation", "video_platforms",
    "external_registration", "separate_registration_hosting", "separate_video_hosting",
    "evidence_confidence", "evidence_completeness", "wistia_customer_status", "wistia_customer_evidence",
    "prospect_status", "opportunity_score", "frequency_points", "fragmentation_points",
    "displacement_points", "compatibility_points", "repurposing_points", "fit_points", "signals_points",
    "buying_signals", "buyer_roles", "opportunity_evidence_urls",
]


def cell(value):
    if isinstance(value, (list, tuple, set)):
        value = " | ".join(str(v) for v in value)
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def write_csv(path, rows, fields):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    with temp.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow({name: cell(row.get(name)) for name in fields})
    temp.replace(path)


def volume_segment(n):
    for ceiling, label in ((0, "0 observed"), (5, "1–5"), (11, "6–11"), (24, "12–24"),
                           (60, "25–60"), (120, "61–120")):
        if n <= ceiling:
            return label
    return "121+"


def qualify(company, events, technologies, signals, check, as_of, weights, suppressed):
    def trailing(days):
        return [event for event in events if event.event_date
                and as_of - timedelta(days=days) < event.event_date <= as_of]

    recent = trailing(365)
    n90, n180, n365 = len(trailing(90)), len(trailing(180)), len(recent)
    prior90 = n180 - n90
    upcoming = sum(bool(event.event_date and event.event_date > as_of) for event in events)
    most_recent = max((event.event_date for event in events
                       if event.event_date and event.event_date <= as_of), default=None)
    on_demand = sum(event.on_demand for event in recent)
    embedded = sum(event.embedded for event in recent)
    series = {event.series.casefold() for event in recent if event.series}
    event_keys = {(source, title_key(w.title))
                  for w in [*recent, *(w for w in events if w.event_date and w.event_date > as_of)]
                  for source in [w.source_url, *w.source_urls]}
    # Merged recordings retain their alternate verified sources.
    event_sources = {source for w in events if w.event_date and w.event_date > as_of - timedelta(days=365)
                     for source in [w.source_url, *w.source_urls]}
    webinar_tech = [t for t in technologies if t.technology in PLATFORMS and t.source_url in event_sources
                    and (t.source_url, title_key(t.webinar_title or "")) in event_keys]
    confirmed = [t for t in technologies if t.status == "confirmed"]
    platforms = {t.technology for t in webinar_tech if t.status == "confirmed"}
    automation = {t.technology for t in confirmed if t.technology in AUTOMATION}
    video = {t.technology for t in confirmed if t.technology in VIDEO}
    inferred = {t.technology for t in webinar_tech if t.status == "inferred" and t.role == "hosting"}
    incumbent = platforms - {"Wistia Webinars"}
    split = any(w.hosting_platform and w.registration_platform and w.hosting_platform != w.registration_platform for w in recent)
    external = any(w.registration_url and not company.owns(w.registration_url) for w in recent)
    separate_video = bool(incumbent and any(t.source_url in event_sources and t.technology in video
                                           and t.webinar_title for t in confirmed))
    employee_count = company.employee_count
    size = ("Unknown" if employee_count is None else "Enterprise" if employee_count > 2000 else
            "Under 20" if employee_count < 20 else "20–2,000")
    kinds = {s.kind for s in signals if s.observed_date and as_of - timedelta(days=180) < s.observed_date <= as_of}
    high_count = sum(w.confidence == "High" for w in recent)
    completeness = round(100 * (high_count + .5 * (n365 - high_count)) / n365) if n365 else 0
    coverage = check["status"] if check else "Unresearched"
    confidence = "High" if n365 and completeness >= 80 else "Medium" if n365 else "Limited"
    public_wistia = company.public_wistia_customer_url
    wistia_webinar = next((t.source_url for t in confirmed if t.technology == "Wistia Webinars"), None)
    listed = suppressed is not None and bool({company.domain, *company.aliases} & suppressed)
    customer_status = ("CRM suppressed" if listed else "Public customer evidence" if public_wistia else
                       "Public Wistia webinar usage" if wistia_webinar else "Unknown")
    prospect = ("Excluded" if listed or public_wistia or wistia_webinar else
                "No dated activity in window" if not n365 else
                "Observable only · CRM unavailable" if suppressed is None else "Passed supplied suppression")
    frequency_factor = 0 if not n365 else (.2 if n365 < 6 else .5 if n365 < 12 else
                       .9 if n365 < 25 else 1 if n365 <= 60 else .75 if n365 <= 120 else .5)
    points = {
        "frequency": weights.frequency * frequency_factor,
        "fragmentation": weights.fragmentation * min(1, .35 * (len(platforms) > 1) + .30 * split +
                                                      .20 * separate_video + .15 * external),
        "displacement": weights.displacement * (1 if 12 <= n365 <= 60 else .5) if incumbent else 0,
        "compatibility": weights.compatibility if automation & {"HubSpot", "Marketo", "Salesforce", "Pardot"} else 0,
        "repurposing": weights.repurposing * min(1, .5 * (on_demand >= 2) + .5 * bool(series) +
                                                 .5 * ("video repurposing" in kinds)),
        "fit": weights.fit * (1 if size == "20–2,000" else .25 if size == "Enterprise" else 0),
        "signals": weights.signals * min(1, .4 * (n90 > prior90 and n90 >= 2) + .25 * ("product launch" in kinds)
                                         + .25 * ("funding" in kinds) + .25 * ("marketing hiring" in kinds)),
    }
    if not n365:
        points = dict.fromkeys(points, 0)
    evidence_urls = sorted({w.source_url for w in recent} | {t.source_url for t in webinar_tech}
                           | {t.source_url for t in confirmed if t.technology in automation | video}
                           | {s.source_url for s in signals if s.kind in kinds})
    observable = sorted(kinds | ({"rising observed volume"} if n90 > prior90 and n90 >= 2 else set())
                        | ({"recurring series"} if series else set())
                        | ({"external registration"} if external else set())
                        | ({"low observed replay availability"} if n365 >= 4 and on_demand / n365 < .25 else set()))
    return dict(
        company=company.name, domain=company.domain, cohort=company.cohort, subvertical=company.subvertical,
        source_url=company.source_url, employee_count=employee_count, employee_source_url=company.employee_source_url,
        size_segment=size, research_status=coverage, pages_researched=check["pages"] if check else 0,
        last_researched=check["checked_at"] if check else None, count_basis="Verified minimum",
        webinars_90d=n90, webinars_180d=n180, webinars_365d=n365, upcoming_webinars=upcoming,
        verified_webinars=len(events), undated_webinars=sum(w.event_date is None for w in events),
        monthly_frequency=round(n365 / 12, 2), most_recent_webinar=most_recent.isoformat() if most_recent else None,
        distinct_series_365d=len(series), frequency_trend=("Rising" if n90 > prior90 else "Falling" if n90 < prior90 else
                                                          "Flat" if n90 else "Insufficient observed activity"),
        percent_on_demand=round(100 * on_demand / n365, 1) if n365 else None,
        percent_embedded=round(100 * embedded / n365, 1) if n365 else None,
        volume_segment=volume_segment(n365), webinar_platforms=sorted(platforms),
        inferred_hosting_platforms=sorted(inferred), automation=sorted(automation), video_platforms=sorted(video),
        external_registration=external, separate_registration_hosting=bool(split), separate_video_hosting=separate_video,
        evidence_confidence=confidence, evidence_completeness=completeness,
        wistia_customer_status=customer_status, wistia_customer_evidence=public_wistia or wistia_webinar,
        prospect_status=prospect, opportunity_score=round(sum(points.values()), 1),
        buying_signals=observable, buyer_roles=sorted({s.role for s in signals if s.role}),
        opportunity_evidence_urls=evidence_urls, **{f"{key}_points": round(value, 1) for key, value in points.items()}
    )


def rank(rows, cohort):
    if not rows:
        return []
    frame = pd.DataFrame(rows)
    subset = frame[frame["cohort"] == cohort]
    activity = subset.sort_values([*ACTIVITY, "domain"], ascending=[False] * len(ACTIVITY) + [True])
    options = subset[(subset["webinars_365d"] > 0) & (subset["prospect_status"] != "Excluded")]
    options = options.sort_values(["opportunity_score", *ACTIVITY, "domain"],
                                  ascending=[False] * (len(ACTIVITY) + 1) + [True])
    opportunity_rank = {row["domain"]: i for i, row in enumerate(options.to_dict("records"), 1)}
    records = activity.to_dict("records")
    for i, row in enumerate(records, 1):
        row["activity_rank"] = i if row["webinars_365d"] else None
        row["opportunity_rank"] = opportunity_rank.get(row["domain"])
    return json.loads(pd.DataFrame(records).to_json(orient="records"))


def report(state, companies, config, as_of, out, suppressed, reviewed_path=None, signals_path=None):
    out.mkdir(parents=True, exist_ok=True)
    selected = {c.domain for c in companies}
    events, tech, signals = defaultdict(list), defaultdict(list), defaultdict(list)
    checkpoint = {row["domain"]: dict(row) for row in state.rows("checkpoints")}
    errors = [dict(row) for row in state.rows("research_errors") if not row["domain"] or row["domain"] in selected]
    for row in state.rows("observations"):
        owner = row["domain"]
        if owner not in selected:
            continue
        events[owner].extend(Webinar.model_validate(item) for item in json.loads(row["webinars"]))
        tech[owner].extend(Technology.model_validate(item) for item in json.loads(row["technology"]))
        signals[owner].extend(Signal.model_validate(item) for item in json.loads(row["signals"]))
    if reviewed_path:
        for row in read_csv(reviewed_path):
            payload = {key: val for key, val in row.items() if val}
            if "source_urls" in payload:
                payload["source_urls"] = payload["source_urls"].split(" | ")
            item = Webinar.model_validate(payload)
            if item.company_domain in selected:
                events[item.company_domain].append(item)
                provider = platform(item.recording_url, VIDEO) if item.recording_url else None
                if provider:
                    tech[item.company_domain].append(Technology(
                        company_domain=item.company_domain, technology=provider, role="video hosting",
                        status="confirmed", source_url=item.source_url,
                        signal=f"Reviewed recording URL {item.recording_url}", webinar_title=item.title,
                    ))
    if signals_path:
        for row in read_csv(signals_path):
            item = Signal.model_validate({key: val for key, val in row.items() if val})
            if item.company_domain in selected:
                signals[item.company_domain].append(item)
    flat_events, flat_tech, flat_signals, summary = [], [], [], []
    for company in companies:
        key = company.domain
        unique = deduplicate(events[key])
        technologies = list({t.model_dump_json(): t for t in tech[key]}.values())
        evidence = list({s.model_dump_json(): s for s in signals[key]}.values())
        summary.append(qualify(company, unique, technologies, evidence, checkpoint.get(key),
                               as_of, config.scoring, suppressed))
        flat_events.extend(item.model_dump(mode="json") for item in unique)
        flat_tech.extend(item.model_dump(mode="json") for item in technologies)
        flat_signals.extend(item.model_dump(mode="json") for item in evidence)
    ranks = []
    for cohort in config.cohorts:
        subset = rank(summary, cohort)
        ranks.extend(subset)
        write_csv(out / f"{cohort}_ranked.csv", subset, COMPANY_FIELDS)
    if suppressed is not None:
        eligible = sorted((r for r in ranks if r["prospect_status"] == "Passed supplied suppression"),
                          key=lambda r: (-r["opportunity_score"], r["domain"]))
        write_csv(out / "actionable_prospects.csv", eligible, COMPANY_FIELDS)
    elif (out / "actionable_prospects.csv").exists():
        (out / "actionable_prospects.csv").unlink()
    flat_events.sort(key=lambda w: (w["company_domain"], w["event_date"] or "", w["title"]))
    write_csv(out / "companies.csv", ranks, COMPANY_FIELDS)
    write_csv(out / "webinars.csv", flat_events, list(Webinar.model_fields))
    write_csv(out / "technology_evidence.csv", flat_tech, list(Technology.model_fields))
    write_csv(out / "qualification_evidence.csv", flat_signals, list(Signal.model_fields))
    write_csv(out / "research_errors.csv", errors,
              ["domain", "stage", "url", "detail", "first_seen", "last_seen", "resolved"])
    external = [dict(row) for row in state.rows("external_candidates") if row["domain"] in selected]
    write_csv(out / "external_event_candidates.csv", external,
              ["domain", "url", "source_url", "reason", "discovered_at"])
    payload = json.dumps({"companies": ranks, "webinars": flat_events, "technology": flat_tech,
                          "asOf": as_of.isoformat(), "crmApplied": suppressed is not None}, ensure_ascii=False)
    payload = payload.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    dashboard = files("webinar_intel").joinpath("dashboard.html").read_text(encoding="utf-8")
    (out / "market_analysis.html").write_text(dashboard.replace("__DATA__", payload), encoding="utf-8")
    method_path = Path("methodology.md")
    if method_path.exists() and method_path.resolve() != (out / "methodology.md").resolve():
        (out / "methodology.md").write_text(method_path.read_text(encoding="utf-8"), encoding="utf-8")
    status = Counter(row["research_status"] for row in ranks)
    quality = [
        "# Research quality", "",
        f"Reporting date {as_of.isoformat()}. All webinar counts are verified minimums.", "",
        "| Cohort | Candidates | Researched | With trailing-year activity | Dated trailing-year events | Undated event records |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for cohort in config.cohorts:
        rows = [r for r in ranks if r["cohort"] == cohort]
        quality.append(f"| {cohort} | {len(rows)} | {sum(r['research_status'] == 'Researched' for r in rows)} | "
                       f"{sum(bool(r['webinars_365d']) for r in rows)} | {sum(r['webinars_365d'] for r in rows)} | "
                       f"{sum(r['undated_webinars'] for r in rows)} |")
    quality += ["", f"Coverage by status — {', '.join(f'{s} {n}' for s, n in sorted(status.items())) or 'no companies'}."
                , f"Open research errors — {sum(not r['resolved'] for r in errors)}."
                , f"CRM suppression supplied — {'yes' if suppressed is not None else 'no'}."
                , "", "The candidate pool is purposive. Coverage and platform distributions describe the observed sample."
                , "See methodology.md for the scoring and coverage definitions."]
    (out / "research_quality.md").write_text("\n".join(quality) + "\n", encoding="utf-8")

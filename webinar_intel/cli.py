import argparse
import asyncio
from collections import Counter, defaultdict
from datetime import date
from importlib.util import find_spec
import json
import logging
import os
from pathlib import Path
import tomllib

from .models import Config, domain
from .pipeline import crawl, discover, load_companies, read_csv, reparse
from .state import State


class JSONLog(logging.Formatter):
    def format(self, record):
        extras = {key: getattr(record, key) for key in
                  ("domain", "status", "pages", "event_sources", "errors", "url")
                  if hasattr(record, key)}
        return json.dumps({"time": self.formatTime(record), "level": record.levelname,
                           "message": record.getMessage(), **extras})


def main():
    parser = argparse.ArgumentParser(prog="webinar-intel")
    parser.add_argument("command", choices=["run", "report", "reparse", "discover", "doctor", "suggest"])
    parser.add_argument("--config", default="config/research.toml")
    parser.add_argument("--companies", action="append")
    parser.add_argument("--urls", action="append")
    parser.add_argument("--directories")
    parser.add_argument("--db", default="state/research.sqlite")
    parser.add_argument("--out", default="output")
    parser.add_argument("--crm", help="Customer suppression CSV with a domain column")
    parser.add_argument("--reviewed-webinars", help="Source-reviewed webinar CSV")
    parser.add_argument("--signals", help="Source-reviewed buying signals CSV")
    parser.add_argument("--as-of", type=date.fromisoformat, default=date.today())
    parser.add_argument("--limit-per-cohort", type=int)
    parser.add_argument("--cohort")
    parser.add_argument("--subvertical")
    parser.add_argument("--refresh", action="store_true", help="Revisit company checkpoints (honors HTTP cache TTL)")
    parser.add_argument("--dry-run", action="store_true", help="Validate and describe the run without network or writes")
    args = parser.parse_args()
    handler = logging.StreamHandler()
    handler.setFormatter(JSONLog())
    logging.basicConfig(level=logging.INFO, handlers=[handler], force=True)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    with open(args.config, "rb") as f:
        config = Config.model_validate(tomllib.load(f))
    if args.command == "doctor":
        print(json.dumps({"libraries": {name: bool(find_spec(name)) for name in
                                       ("httpx", "lxml", "pandas", "pydantic", "playwright")},
                          "search_key_configured": bool(os.getenv(config.search.key_env)),
                          "llm_key_configured": bool(os.getenv("OPENAI_API_KEY")),
                          "database": args.db}, indent=2))
        return
    if args.limit_per_cohort is not None and args.limit_per_cohort < 1:
        parser.error("--limit-per-cohort must be positive")
    companies = load_companies(args.companies or ["config/pilot_companies.csv"], config)
    seen = Counter()
    companies = [c for c in companies
                 if (not args.cohort or c.cohort == args.cohort)
                 and (not args.subvertical or c.subvertical == args.subvertical)]
    if args.limit_per_cohort:
        limited = []
        for company in companies:
            if seen[company.cohort] < args.limit_per_cohort:
                limited.append(company)
                seen[company.cohort] += 1
        companies = limited
    hints = defaultdict(list)
    for file in args.urls or ([] if args.companies else ["config/pilot_urls.csv"]):
        for row in read_csv(file):
            hints[domain(row["domain"])].append(row["url"])
    directories = read_csv(args.directories) if args.directories else []
    suppressed = {domain(row["domain"]) for row in read_csv(args.crm)} if args.crm else None
    if args.dry_run:
        print(json.dumps({"command": args.command, "companies": dict(Counter(c.cohort for c in companies)),
                          "cohort_targets": {c: v.target for c, v in config.cohorts.items()},
                          "provider": config.search.provider, "search_key_configured": bool(os.getenv(config.search.key_env)),
                          "crm_supplied": suppressed is not None, "budget": config.budget.model_dump(),
                          "as_of": args.as_of.isoformat()}, indent=2))
        return
    state = State(args.db)
    if args.command == "discover":
        from .report import write_csv
        candidates = asyncio.run(discover(companies, state, config, directories))
        write_csv(Path(args.out) / "discovery_candidates.csv", candidates,
                  ["cohort", "subvertical", "domain", "name", "source_url", "method", "status"])
        return
    if args.command == "suggest":
        from .suggest import suggest
        asyncio.run(suggest(state, companies, args.out, config.budget.requests))
        return
    for company in companies:
        state.save_company(company)
    if args.command == "run":
        asyncio.run(crawl(companies, hints, state, config, date.today(), args.refresh))
    if args.command == "reparse":
        reparse(companies, state, date.today())
    from .report import report
    reviewed = args.reviewed_webinars or ("config/pilot_reviewed_webinars.csv" if not args.companies else None)
    signals = args.signals or ("config/pilot_reviewed_signals.csv" if not args.companies else None)
    report(state, companies, config, args.as_of, Path(args.out), suppressed, reviewed, signals)


if __name__ == "__main__":
    main()

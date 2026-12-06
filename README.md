# Webinar Market Intelligence Agent

Python research pipeline for evidence-based webinar activity and Wistia opportunity ranking. The December 5, 2026 pilot is in [pilot](pilot/market_analysis.html). Open the HTML file directly in a browser. It has no third-party scripts or runtime dependencies. Read [research quality](pilot/research_quality.md) and [methodology](methodology.md) with the rankings.

## Installation

Use Python 3.11 or newer. Run commands from this directory.

```sh
python -m venv .venv
. .venv/bin/activate
python -m pip install -e .
python -m webinar_intel.cli doctor
python -m unittest discover -s tests -v
```

Optional Chromium support requires `python -m pip install -e '.[browser]'` and `python -m playwright install chromium`. Set `WEBINAR_CHROMIUM_PATH` to use a system Chromium and set a positive `budget.render_pages`. The pilot used HTTP parsing.

## Reproduce or refresh

```sh
python -m webinar_intel.cli run --dry-run --limit-per-cohort 25
python -m webinar_intel.cli run --db state/pilot.sqlite --out pilot --limit-per-cohort 25
python -m webinar_intel.cli run --db state/pilot.sqlite --out pilot --limit-per-cohort 25 --refresh
python -m webinar_intel.cli report --db state/pilot.sqlite --out pilot --as-of 2026-12-05
python -m webinar_intel.cli reparse --db state/pilot.sqlite --out pilot --as-of 2026-12-05
```

The first three commands default to today's date. `report` is offline and uses stored observations. `reparse` is offline and regenerates observations from the cached HTTP pages in the same database. A historical report date changes window calculations. It cannot reconstruct previously unseen website content. The default pilot manifest also imports the bundled source-reviewed webinar and signal CSVs. The bundled pilot exports can be viewed without the crawl cache.

The default run uses `config/pilot_companies.csv` and `config/pilot_urls.csv`. To use another universe, pass `--companies company_list.csv` and optionally repeat `--companies` or `--urls`. Filter by `--cohort` and `--subvertical`. A company CSV requires `name,domain,cohort,subvertical,source_url`. Optional fields are `aliases` (pipe delimited), `employee_count` together with `employee_source_url`, and `public_wistia_customer_url`. A hints CSV uses `domain,url`.

Adjust subverticals and targets, score weights, worker concurrency, per-host spacing, per-company page limits, total HTTP/API budgets, retry limits, browser budget, archive lookback and cache age in `config/research.toml`. Company checkpoints persist separately from HTTP cache entries. `--refresh` revisits successful companies while honoring the cache TTL. Use `cache_days = 0` in a refreshed run when checking live changes. Keep one research writer per SQLite database for coherent checkpoint scheduling.

## Expand discovery after pilot review

```sh
python -m webinar_intel.cli discover --config config/research.toml \
  --directories config/approved_directories.csv --db state/discovery.sqlite --out discovery
```

Create the directory manifest with columns `cohort,subvertical,url,anchor_xpath`. Use a selector that targets direct vendor website anchors on each terms-permitted directory, marketplace, VC portfolio, association list or exhibitor list. To also search, set a positive `budget.searches` and export `BRAVE_SEARCH_API_KEY` through your shell or secret manager. Review `discovery_candidates.csv` for canonical domains and vendor classification. Merge accepted rows into a company manifest using the columns above. Candidate discovery targets 500 per cohort when sources support it. It does not force the target or crawl the candidate universe automatically.

For partner and YouTube research, review the off-site leads in `external_event_candidates.csv` and check company-channel recordings. Verify the host and original event date before adding the record via `--reviewed-webinars reviewed.csv`. The CSV uses the same field names as `webinars.csv`, with one source URL and required title, company domain, date discovered, confidence and evidence. Optional `source_urls` uses pipe-delimited URLs with spaces around the separator. Add manually verified funding, hiring, product launches or repurposing with `--signals signals.csv`, using `qualification_evidence.csv` as the schema. The optional `suggest` command sends bounded excerpts from cached public webinar pages to OpenAI after explicit invocation. Set `OPENAI_API_KEY` and, optionally, `WEBINAR_LLM_MODEL`. Limit paid calls by running with a reduced `budget.requests`. Suggestions require source review before import.

## CRM suppression

```sh
python -m webinar_intel.cli report --db state/pilot.sqlite --out qualified \
  --crm /path/to/customer_domains.csv
```

The CRM file requires a `domain` column. Matched customers and public Wistia customer or webinar evidence stay in the market data and are suppressed from `actionable_prospects.csv`. Only share the output with people authorized to see its CRM-derived statuses. Without a CRM file the dashboard shows observable opportunities. Current account status remains unknown where evidence is unavailable.

## Outputs

- `companies.csv` holds activity, research status and score components. The two cohort-ranked exports include independent activity and opportunity rank.
- `webinars.csv` holds deduplicated event evidence including undated events. `technology_evidence.csv` and `qualification_evidence.csv` hold supporting source records.
- `research_errors.csv` records access and extraction problems. `research_quality.md` gives coverage and validation notes.
- `market_analysis.html` includes filters, both leaderboards, opportunity rankings and linked source records.

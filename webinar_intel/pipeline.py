import asyncio
from collections import defaultdict
import csv
from datetime import date, timedelta
import heapq
import json
import logging
import os
from pathlib import Path
import re
from urllib.parse import urlsplit
from xml.etree import ElementTree

import httpx
from lxml import etree, html

from .extract import NAV, VIDEO, WEBINAR, extract, platform, safe_link, webinar_platform
from .fetch import BudgetExhausted, FetchError, Fetcher, fresh
from .models import Company, clean_url, domain

LOG = logging.getLogger(__name__)


def read_csv(path):
    with Path(path).open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def load_companies(paths, config):
    companies = {}
    aliases = {}
    for path in paths:
        for row in read_csv(path):
            values = {key: val for key, val in row.items() if val and val.strip()}
            if "aliases" in values:
                values["aliases"] = values["aliases"].split("|")
            company = Company.model_validate(values)
            if company.cohort not in config.cohorts or company.subvertical not in config.cohorts[company.cohort].subverticals:
                raise ValueError(f"Unconfigured cohort/subvertical for {company.domain}")
            overlap = {aliases[d] for d in [company.domain, *company.aliases] if d in aliases}
            if overlap:
                # Preserve the first canonical company and union its known aliases.
                if len(overlap) > 1:
                    raise ValueError(f"Conflicting canonical domains for {company.domain}")
                canonical = overlap.pop()
                existing = companies[canonical]
                company = existing.model_copy(update={"aliases": sorted(set(
                    [*existing.aliases, company.domain, *company.aliases]) - {canonical})})
            companies[company.domain] = company
            for key in [company.domain, *company.aliases]:
                aliases[key] = company.domain
    return list(companies.values())


class Search:
    def __init__(self, config, state, fetcher):
        self.cfg = config.search
        self.state = state
        self.fetcher = fetcher
        self.remaining = config.budget.searches
        self.key = os.getenv(self.cfg.key_env)
        self.lock = asyncio.Lock()
        self.config_error = None if self.cfg.provider == "brave" else "Unsupported search API provider"
        if self.remaining and not self.key:
            self.config_error = f"Missing search API variable {self.cfg.key_env}"
        if self.config_error:
            self.state.error("", "search_config", "", self.config_error)
        elif self.remaining:
            self.state.resolve("", "search_config", "")

    async def query(self, query, offset=0):
        cache_key = f"{offset}:{query}"
        cached = self.state.cached_search(self.cfg.provider, cache_key)
        if cached and fresh(cached["checked_at"], self.fetcher.budget.cache_days):
            return json.loads(cached["data"])
        if not self.remaining or self.config_error:
            return []
        async with self.lock:
            if not self.remaining:
                return []
            self.remaining -= 1
            headers = {"X-Subscription-Token": self.key, "Accept": "application/json"}
            try:
                for attempt in range(self.fetcher.budget.retries + 1):
                    response = await self.fetcher.client.get("https://api.search.brave.com/res/v1/web/search",
                                                            params={"q": query, "count": 20, "offset": offset}, headers=headers)
                    if response.status_code not in {429, 500, 502, 503, 504} or attempt == self.fetcher.budget.retries:
                        break
                    delay = self.fetcher.retry_delay(response.headers.get("retry-after"), attempt)
                    if delay > 60:
                        break
                    await asyncio.sleep(delay)
                response.raise_for_status()
                results = [{"url": row["url"], "title": row.get("title", "")}
                           for row in response.json().get("web", {}).get("results", []) if "url" in row]
                self.state.save_search(self.cfg.provider, cache_key, results)
                self.state.resolve("", "search", query)
                return results
            except (httpx.HTTPError, ValueError) as exc:
                self.state.error("", "search", query, type(exc).__name__)
                return []


def sitemap_links(page, company, today, lookback):
    try:
        root = ElementTree.fromstring(page.body)
    except ElementTree.ParseError as exc:
        raise FetchError("Response is not valid sitemap XML") from exc
    candidate = []
    for entry in root:
        values = {child.tag.rsplit("}", 1)[-1]: child.text or "" for child in entry}
        url = safe_link(page.url, values.get("loc"))
        if not url or not company.owns(url):
            continue
        path = urlsplit(url).path
        if entry.tag.rsplit("}", 1)[-1] == "sitemap":
            priority = 3 if NAV.search(path.replace("sitemap", "")) else 8
        elif WEBINAR.search(path.replace("-", " ").replace("_", " ")) or re.search(r"/events?/", path):
            if values.get("lastmod"):
                try:
                    if date.fromisoformat(values["lastmod"][:10]) < today - timedelta(days=lookback):
                        continue
                except ValueError:
                    pass
            priority = 4
        else:
            continue
        candidate.append((priority, url))
    return sorted(candidate)[:500]


async def research_company(company, hints, state, fetcher, search, config, today):
    queue = []
    queued = {}
    visited = set()
    count = 0
    errors = 0
    event_sources = 0
    scope_sources = 0
    truncated = False

    def enqueue(priority, url):
        try:
            url = clean_url(url)
            if (url in visited or queued.get(url, 99) <= priority or not company.owns(url)
                    or re.search(r"/(?:[-a-z]{2,5}/)?(?:tag|author)/|/wp-content/|^/(?:fr|es|it|de|ja|pt-br|en-in|en-nl|en-sg|en-ca)/",
                                 urlsplit(url).path, re.I)):
                return
        except ValueError:
            return
        queued[url] = priority
        heapq.heappush(queue, (priority, len(queued), url))

    # Reserve early slots for the home page, declared sitemaps and curated hubs.
    enqueue(0, company.source_url)
    enqueue(0, f"https://{company.domain}/webinars")
    for url in hints:
        enqueue(0, url)
    root = company.source_url
    try:
        for sitemap in (await fetcher.sitemaps(root))[:2]:
            enqueue(2, sitemap)
        state.resolve(company.domain, "sitemap_discovery", root)
    except (FetchError, ValueError) as exc:
        state.error(company.domain, "sitemap_discovery", root, str(exc))
    if config.search.webinars and search.remaining:
        pattern_queries = [
            f"site:{company.domain} (webinar OR webinars OR webcast) (upcoming OR register)",
            f'site:{company.domain} webinar "on demand"',
            f'"{company.name}" webinar {today.year}',
            f'"{company.name}" webinar {today.year - 1}',
            f'"{company.name}" webinars YouTube recordings',
        ]
        for query in pattern_queries[:config.budget.searches_per_company]:
            for row in await search.query(query):
                url = safe_link(root, row["url"])
                if not url:
                    continue
                if not company.owns(url) and (platform(url, VIDEO) == "YouTube" or WEBINAR.search(row["title"])):
                    state.external_candidate(company.domain, url, root, "Search result requires host and date review")
                else:
                    enqueue(1, url)
    while queue and len(visited) < config.budget.pages_per_company:
        priority, _, url = heapq.heappop(queue)
        if url in visited or queued[url] != priority:
            continue
        visited.add(url)
        try:
            page = await fetcher.get(url)
            if page.status != 200:
                raise FetchError(f"HTTP {page.status}")
            if not company.owns(page.url):
                if webinar_platform(page.url):
                    state.external_candidate(company.domain, page.url, url,
                                             "Company event redirect requires host and date review")
                raise FetchError(f"Redirect outside canonical domain/aliases: {page.url}")
            state.resolve(company.domain, "page", url)
            if re.search(r"\.xml(?:\.gz)?$|sitemap", urlsplit(page.url).path, re.I) and page.body.lstrip().startswith((b"<?xml", b"<urlset", b"<sitemapindex")):
                for rank, found in sitemap_links(page, company, today, config.budget.lookback_days):
                    if found != url:
                        enqueue(rank, found)
                continue
            count += 1
            if page.url != url:
                visited.add(page.url)
            extracted = extract(page.url, page.body, company, today)
            if (not extracted.webinars and not extracted.links and WEBINAR.search(page.url)
                    and fetcher.render_remaining):
                rendered = await fetcher.render(page.url)
                if rendered:
                    extracted = extract(rendered.url, rendered.body, company, today)
            if extracted.webinars:
                event_sources += 1
            if WEBINAR.search(page.url) or len(extracted.links) >= 2:
                scope_sources += 1
            for rank, found in extracted.links:
                enqueue(rank, found)
            for found in extracted.external_links:
                state.external_candidate(company.domain, found, page.url, "Company page links to a recording or channel")
            state.observe(company.domain, page.url, extracted.webinars, extracted.technology, extracted.signals)
        except BudgetExhausted as exc:
            state.error(company.domain, "budget", url, str(exc))
            truncated = True
            break
        except (FetchError, ValueError, etree.LxmlError, ElementTree.ParseError) as exc:
            state.error(company.domain, "page", url, str(exc)[:500])
            errors += 1
    if truncated:
        status = "Partial"
    elif not count:
        status = "Blocked"
    elif not event_sources and scope_sources < 2:
        status = "Limited"
    else:
        status = "Researched"
    state.checkpoint(company.domain, status, count)
    LOG.info("company researched", extra={"domain": company.domain, "status": status,
                                         "pages": count, "event_sources": event_sources, "errors": errors})


async def crawl(companies, hints, state, config, today, force=False):
    checkpoint = {row["domain"]: row for row in state.rows("checkpoints")}
    async with Fetcher(state, config.budget) as fetcher:
        search = Search(config, state, fetcher)
        gate = asyncio.Semaphore(config.budget.concurrency)

        async def work(company):
            previous = checkpoint.get(company.domain)
            if (previous and previous["status"] == "Researched" and not force
                    and fresh(previous["checked_at"], config.budget.refresh_days)):
                return
            async with gate:
                await research_company(company, hints.get(company.domain, []),
                                       state, fetcher, search, config, today)

        await asyncio.gather(*(work(company) for company in companies))


async def discover(companies, state, config, directories):
    """Find candidate company domains. Search hits require human classification review."""
    candidates = {}
    known = {d for company in companies for d in [company.domain, *company.aliases]}
    counts = defaultdict(int)
    for company in companies:
        counts[company.cohort] += 1

    def add(cohort, subvertical, url, label, source, method):
        if cohort not in config.cohorts or subvertical not in config.cohorts[cohort].subverticals:
            raise ValueError(f"Unconfigured discovery category: {cohort}/{subvertical}")
        candidate = domain(url)
        if (candidate in known or candidate in candidates
                or counts[cohort] >= config.cohorts[cohort].target):
            return
        candidates[candidate] = {
            "cohort": cohort, "subvertical": subvertical, "domain": candidate,
            "name": label[:180] or candidate, "source_url": source, "method": method,
            "status": "requires review",
        }
        counts[cohort] += 1

    async with Fetcher(state, config.budget) as fetcher:
        for row in directories:
            url = row["url"]
            try:
                page = await fetcher.get(url)
                if page.status != 200:
                    raise FetchError(f"HTTP {page.status}")
                root = html.fromstring(page.body)
                # Configure a directory-specific XPath pointing to vendor website anchors.
                for anchor in root.xpath(row["anchor_xpath"]):
                    if not isinstance(anchor, html.HtmlElement) or anchor.tag != "a":
                        continue
                    link = safe_link(page.url, anchor.get("href"))
                    if link and domain(link) != domain(page.url):
                        add(row["cohort"], row["subvertical"], link, anchor.text_content().strip(), page.url, "directory")
                state.resolve("", "directory", url)
            except (FetchError, ValueError, etree.LxmlError) as exc:
                state.error("", "directory", url, str(exc))
        search = Search(config, state, fetcher)
        if config.search.discovery:
            exhausted = set()
            for offset in range(10):
                for vertical, cohort in config.cohorts.items():
                    for subset in cohort.subverticals:
                        if search.config_error or counts[vertical] >= cohort.target:
                            break
                        if (vertical, subset) in exhausted:
                            continue
                        results = await search.query(f'{subset} B2B software vendor official product platform', offset)
                        if not results:
                            exhausted.add((vertical, subset))
                        for row in results:
                            url = safe_link("https://search.brave.com", row["url"])
                            if url and urlsplit(url).path.rsplit("/", 1)[0] in {"", "/en"}:
                                add(vertical, subset, url, row["title"], url, "search")
                                if counts[vertical] >= cohort.target:
                                    break
    return list(candidates.values())


def reparse(companies, state, today):
    """Reapply the extractor to previously fetched company pages without network."""
    by_domain = {company.domain: company for company in companies}
    for row in state.rows("observations"):
        company = by_domain.get(row["domain"])
        cached = state.cache(row["url"])
        if company and cached and cached["status"] == 200:
            extracted = extract(row["url"], cached["body"], company, today)
            for found in extracted.external_links:
                state.external_candidate(company.domain, found, row["url"], "Company page links to a recording or channel")
            state.observe(company.domain, row["url"], extracted.webinars,
                          extracted.technology, extracted.signals)

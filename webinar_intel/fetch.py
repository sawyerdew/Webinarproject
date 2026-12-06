import asyncio
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import logging
import os
import time
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import httpx

from .models import clean_url, public_url

AGENT = "WebinarResearchBot"
LOG = logging.getLogger(__name__)


class FetchError(Exception):
    pass


class BudgetExhausted(FetchError):
    pass


@dataclass
class Page:
    url: str
    status: int
    body: bytes


def fresh(checked_at, days):
    return datetime.now(timezone.utc) - datetime.fromisoformat(checked_at) < timedelta(days=days)


class Fetcher:
    def __init__(self, state, budget):
        self.state = state
        self.budget = budget
        self.client = httpx.AsyncClient(timeout=budget.timeout, headers={"User-Agent": AGENT})
        self.remaining = budget.requests
        self.render_remaining = budget.render_pages
        self.locks = defaultdict(asyncio.Lock)
        self.robots_locks = defaultdict(asyncio.Lock)
        self.delays = defaultdict(lambda: budget.per_host_seconds)
        self.next_request = defaultdict(float)
        self.robots = {}
        self.robots_failures = {}
        self.browser = None
        self.playwright = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        if self.browser:
            await self.browser.close()
        if self.playwright:
            await self.playwright.stop()
        await self.client.aclose()

    def charge(self):
        if self.remaining <= 0:
            raise BudgetExhausted("HTTP request budget exhausted")
        self.remaining -= 1

    @staticmethod
    def retry_delay(value, attempt):
        if not value:
            return 2 ** attempt
        try:
            return max(0, int(value))
        except ValueError:
            try:
                return max(0, (parsedate_to_datetime(value) - datetime.now(timezone.utc)).total_seconds())
            except (ValueError, TypeError):
                return 2 ** attempt

    async def request(self, url):
        parsed = urlsplit(public_url(url))
        host = parsed.hostname.removeprefix("www.")
        async with self.locks[host]:
            for attempt in range(self.budget.retries + 1):
                delay = self.next_request[host] - time.monotonic()
                if delay > 60:
                    raise FetchError("Server retry window exceeds 60 seconds")
                if delay > 0:
                    await asyncio.sleep(delay)
                self.charge()
                self.next_request[host] = time.monotonic() + self.delays[host]
                try:
                    async with self.client.stream("GET", url) as response:
                        status, headers = response.status_code, response.headers
                        if status in {429, 500, 502, 503, 504}:
                            self.next_request[host] = max(self.next_request[host], time.monotonic() +
                                                          self.retry_delay(headers.get("retry-after"), attempt))
                            if attempt < self.budget.retries:
                                continue
                        body = bytearray()
                        if status == 200:
                            async for chunk in response.aiter_bytes():
                                body.extend(chunk)
                                if len(body) > self.budget.max_bytes:
                                    raise FetchError("Response exceeds byte limit")
                        LOG.debug("fetch", extra={"url": url, "status": status})
                        return status, headers, bytes(body)
                except httpx.TransportError as exc:
                    if attempt == self.budget.retries:
                        raise FetchError(f"{type(exc).__name__}: {exc}") from exc
                    self.next_request[host] = max(self.next_request[host], time.monotonic() + 2 ** attempt)

    async def allowed(self, url):
        parsed = urlsplit(public_url(url))
        origin = f"{parsed.scheme}://{parsed.netloc}"
        async with self.robots_locks[origin]:
            if origin in self.robots_failures:
                raise FetchError(self.robots_failures[origin])
            if origin not in self.robots:
                path = origin + "/robots.txt"
                cached = self.state.cache(path)
                if cached and fresh(cached["checked_at"], self.budget.cache_days):
                    status, body = cached["status"], cached["body"]
                else:
                    dest = path
                    for _ in range(5):
                        status, headers, body = await self.request(dest)
                        if status not in {301, 302, 303, 307, 308} or "location" not in headers:
                            break
                        dest = public_url(urljoin(dest, headers["location"]))
                    if status in {200, 404, 410}:
                        self.state.save_cache(path, dest, status, body)
                if status not in {200, 404, 410}:
                    self.robots_failures[origin] = f"robots.txt unavailable (HTTP {status}) at {path}"
                    raise FetchError(self.robots_failures[origin])
                robot = RobotFileParser()
                decoded = body.decode("utf-8-sig", errors="replace")
                if status == 200 and decoded.lstrip().startswith("<"):
                    raise FetchError(f"Unexpected HTML for robots.txt at {path}")
                robot.parse(decoded.splitlines())
                delay = robot.crawl_delay(AGENT) or 0
                rate = robot.request_rate(AGENT)
                if rate and rate.requests:
                    delay = max(delay, rate.seconds / rate.requests)
                host = parsed.hostname.removeprefix("www.")
                self.delays[host] = max(self.delays[host], delay)
                self.robots[origin] = robot, [
                    line.split(":", 1)[1].strip() for line in decoded.splitlines()
                    if line.lower().startswith("sitemap:")
                ]
            if not self.robots[origin][0].can_fetch(AGENT, url):
                raise FetchError(f"robots.txt disallows {url}")

    async def sitemaps(self, url):
        await self.allowed(url)
        parsed = urlsplit(url)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        return self.robots[origin][1] or [origin + "/sitemap.xml"]

    async def get(self, url):
        url = clean_url(url)
        dest = url
        for _ in range(7):
            await self.allowed(dest)
            cached = self.state.cache(dest)
            if cached and fresh(cached["checked_at"], self.budget.cache_days):
                if cached["final_url"] != dest:
                    dest = cached["final_url"]
                    continue
                return Page(dest, cached["status"], cached["body"])
            status, headers, body = await self.request(dest)
            if status in {301, 302, 303, 307, 308} and "location" in headers:
                dest = clean_url(urljoin(dest, headers["location"]))
                continue
            if status in {200, 404, 410}:
                self.state.save_cache(url, dest, status, body)
                if dest != url:
                    self.state.save_cache(dest, dest, status, body)
            return Page(dest, status, body)
        raise FetchError("Redirect limit exceeded")

    async def render(self, url):
        if self.render_remaining <= 0:
            return None
        self.render_remaining -= 1
        if not self.browser:
            try:
                from playwright.async_api import async_playwright
                self.playwright = await async_playwright().start()
                proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("HTTP_PROXY")
                self.browser = await self.playwright.chromium.launch(
                    proxy={"server": proxy} if proxy else None,
                    executable_path=os.environ.get("WEBINAR_CHROMIUM_PATH"),
                )
            except Exception as exc:
                raise FetchError(f"Playwright unavailable: {type(exc).__name__}") from exc
        context = await self.browser.new_context(user_agent=AGENT, service_workers="block")
        try:
            async def handle(route):
                if route.request.method != "GET" or route.request.resource_type in {"image", "media", "font"}:
                    await route.abort()
                    return
                try:
                    response = await self.get(route.request.url)
                    # Browser redirect handling can skip route checks. Redirects are
                    # fetched through the same HTTP client before fulfilling a route.
                    if response.url != route.request.url and route.request.resource_type == "document":
                        await route.abort()
                        return
                    suffix = urlsplit(response.url).path.lower()
                    types = {"script": "application/javascript", "stylesheet": "text/css",
                             "xhr": "application/json", "fetch": "application/json", "document": "text/html"}
                    content_type = "application/javascript" if suffix.endswith(".js") else types.get(route.request.resource_type)
                    await route.fulfill(status=response.status, body=response.body, content_type=content_type)
                except (FetchError, ValueError):
                    await route.abort()

            await context.route("**/*", handle)
            page = await context.new_page()
            await page.goto(url, timeout=int(self.budget.timeout * 1000), wait_until="networkidle")
            content = (await page.content()).encode()
            if len(content) > self.budget.max_bytes:
                raise FetchError("Rendered response exceeds byte limit")
            return Page(page.url, 200, content)
        except Exception as exc:
            raise FetchError(f"Render failed: {type(exc).__name__}") from exc
        finally:
            await context.close()

import asyncio
from datetime import date
from pathlib import Path
import tempfile
import unittest

import httpx

from webinar_intel.extract import deduplicate, extract
from webinar_intel.fetch import FetchError, Fetcher
from webinar_intel.models import Budget, Company, Scoring, Webinar, clean_url
from webinar_intel.report import qualify, rank
from webinar_intel.state import State

DAY = date(2026, 12, 5)
COMPANY = Company(domain="www.vendor.example", name="Vendor", cohort="cybersecurity",
                  subvertical="Endpoint security", source_url="https://vendor.example/")


def event(title="A real webinar", when=DAY, **overrides):
    attributes = dict(title=title, event_date=when, company_domain=COMPANY.domain,
                      source_url="https://vendor.example/webinars/test", date_discovered=DAY,
                      confidence="High", evidence="Official program")
    return Webinar(**(attributes | overrides))


class ExtractionTests(unittest.TestCase):
    def parse(self, body, path="/webinars/test"):
        return extract(f"https://vendor.example{path}", f"<html><body><main>{body}</main></body></html>".encode(), COMPANY, DAY)

    def test_original_date_and_platform_roles(self):
        result = self.parse("""
            <h1>Securing Modern Workloads</h1><p>Live webinar on securing workloads.</p>
            <p>Event date: December 3, 2026</p>
            <a href="https://vendor.zoom.us/webinar/register/unique">Register</a>
            <iframe src="https://fast.wistia.net/embed/iframe/xyz"></iframe>
        """)
        self.assertEqual(len(result.webinars), 1)
        webinar = result.webinars[0]
        self.assertEqual(webinar.event_date, date(2026, 12, 3))
        self.assertEqual(webinar.registration_platform, "Zoom")
        self.assertIsNone(webinar.hosting_platform)
        self.assertTrue(webinar.embedded)
        self.assertIn(("Zoom", "hosting", "inferred"),
                      {(t.technology, t.role, t.status) for t in result.technology})
        self.assertNotIn("Wistia Webinars", {t.technology for t in result.technology})

    def test_wistia_event_link_requires_event_specific_path(self):
        result = self.parse("""
            <h1>Cloud Security Clinic</h1><p>Live webinar on securing workloads.</p>
            <p>Event date: December 9, 2026</p>
            <a href="https://vendor.wistia.com/live/events/example">Register</a>
            <a href="https://vendor.wistia.com/s/ordinary-media">Learn more</a>
        """)
        self.assertEqual(result.webinars[0].registration_platform, "Wistia Webinars")
        self.assertEqual(len([t for t in result.technology if t.status == "confirmed"]), 1)

    def test_calendar_in_person_and_unrelated_copy(self):
        result = self.parse("""
            <h1>Webinars &amp; Events</h1>
            <article><h2>Conference welcome reception</h2><p>In-person event</p>
              <p>December 3, 2026</p><a href="/events/reception">Register</a></article>
            <article><h2>Practical Controls for Endpoint Security</h2>
              <p>Webinar</p><p>December 2, 2026</p><a href="/webinars/controls">Register</a></article>
        """, "/events/")
        self.assertEqual([(w.title, w.event_date) for w in result.webinars],
                         [("Practical Controls for Endpoint Security", date(2026, 12, 2))])

    def test_original_date_not_deadline_or_publication(self):
        result = self.parse("""
          <h1>Preparing for new rules</h1><p>On-demand webinar</p>
          <p>Written by Jane Support</p><time datetime="2026-10-15">October 15, 2026</time>
          <p>Prepare for the January 1, 2027, regulatory deadline.</p><a href="/recording">Watch now</a>
        """)
        self.assertEqual(len(result.webinars), 1)
        self.assertIsNone(result.webinars[0].event_date)

    def test_host_credit_is_not_a_separate_event(self):
        result = self.parse("""
            <h1>Training sessions</h1>
            <article><h2>First independent workshop session</h2><h4>Hosted by A Person</h4>
            <p>December 3, 2026</p><a href="https://vendor.zoom.us/webinar/register/unique">Register</a></article>
        """)
        self.assertEqual([w.title for w in result.webinars], ["First independent workshop session"])

    def test_replay_merges_and_repeated_dates_stay_distinct(self):
        dated = event(when=date(2026, 11, 1))
        replay = event("A real webinar replay", None, on_demand=True,
                       source_url="https://vendor.example/replay", recording_url="https://vendor.example/replay")
        self.assertEqual(len(deduplicate([dated, replay])), 1)
        self.assertTrue(deduplicate([dated, replay])[0].on_demand)
        self.assertEqual(len(deduplicate([dated, event(), replay])), 2)

    def test_detail_link_merges_calendar_title_variant(self):
        direct = event("Technology Briefing Extended Title", event_page_url="https://vendor.example/briefing")
        card = event("A Different Calendar Title", confidence="Medium",
                     event_page_url="https://vendor.example/briefing")
        self.assertEqual(len(deduplicate([direct, card])), 1)


class FetchTests(unittest.IsolatedAsyncioTestCase):
    async def test_redirect_robots_and_cache(self):
        with tempfile.TemporaryDirectory() as temp:
            state = State(Path(temp) / "test.sqlite")
            calls = []

            def respond(request):
                url = str(request.url)
                calls.append(url)
                if url.endswith("/robots.txt"):
                    return httpx.Response(200, text="User-agent: *\nDisallow: /private\n")
                if url.endswith("/redirect"):
                    return httpx.Response(302, headers={"Location": "https://other.example/private"})
                return httpx.Response(200, text="public")

            async with Fetcher(state, Budget(per_host_seconds=.001)) as fetcher:
                await fetcher.client.aclose()
                fetcher.client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
                with self.assertRaisesRegex(FetchError, "robots.txt disallows"):
                    await fetcher.get("https://vendor.example/redirect")
                self.assertNotIn("https://other.example/private", calls)
                for _ in range(2):
                    await fetcher.get("https://vendor.example/public")
                self.assertEqual(calls.count("https://vendor.example/public"), 1)


class ReportTests(unittest.TestCase):
    def test_verified_minimum_and_suppression(self):
        events = [event("Recent activity"), event("Undated replay", None),
                  event("Upcoming event", date(2026, 12, 10))]
        args = COMPANY, events, [], [], None, DAY, Scoring()
        visible = qualify(*args, None)
        excluded = qualify(*args, {COMPANY.domain})
        self.assertEqual(visible["webinars_365d"], 1)
        self.assertEqual(visible["upcoming_webinars"], 1)
        self.assertEqual(visible["undated_webinars"], 1)
        self.assertEqual(visible["wistia_customer_status"], "Unknown")
        self.assertEqual(excluded["prospect_status"], "Excluded")
        self.assertEqual(rank([excluded], "cybersecurity")[0]["activity_rank"], 1)
        self.assertIsNone(rank([excluded], "cybersecurity")[0]["opportunity_rank"])

    def test_url_validation(self):
        self.assertEqual(clean_url("https://vendor.example/page?utm_source=x&k=y#section"),
                         "https://vendor.example/page?k=y")
        with self.assertRaises(ValueError):
            clean_url("http://127.0.0.1/path")


if __name__ == "__main__":
    unittest.main()

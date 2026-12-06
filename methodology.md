# Webinar market intelligence methodology

## Population and evidence

The pilot uses a purposive panel of 25 cybersecurity vendors and 25 vertical SaaS vendors. Companies were selected for subvertical coverage and publicly identifiable vendor domains. The panel includes companies with unknown headcount and enterprise operators. It does not estimate prevalence in either full market. The provided configuration includes all requested subverticals. Some are absent from the 50-company panel.

Public search results supplied navigation URLs for this pilot. The crawler followed company websites, webinar archives, event calendars, resource centers, marketing subdomains and robot-declared or conventional sitemaps. The seed file records the origin of each starting URL. Search-result counts and snippets never supply automated webinar counts. The Brave adapter and configurable directory selectors generate reviewable candidates for later runs. Candidate review resolves vendor identity, domain aliases, subvertical and source terms before import. A search API credential was unavailable during this pilot. No large-scale crawl was run.

## Event extraction and counts

- Public Event JSON-LD, individual event pages and scoped listing cards qualify when their context supports an individual webinar, webcast, online training, virtual summit, or similar online session. The parser excludes obvious in-person, sponsor-only, investor, podcast and generic video pages. Joint-host signals include explicit co-hosting and partnership language. Partner speakers alone do not establish joint hosting.
- Date extraction prioritizes Event start dates, explicitly labelled event dates and compact event-calendar fields. Publication dates, dates mentioned in general prose and upload dates alone cannot establish the broadcast date. Events with verified format and no usable date remain in the webinar export. They add zero to all date-based counts. Original and replay links merge by domain, event title, linked event URL, provider registration URL and compatible date. Same-title broadcasts on different dates can stay separate.
- Counts use inclusive reporting day and exclusive lower windows. Upcoming counts require an explicit date after the reporting day. Frequency is the 365-day count divided by 12. Trend compares the latest 90 days with the preceding 90 days. Series counts rely on explicit labels or episode patterns. Replay and embed percentages use the dated trailing-year event denominator. Embed detection requires an attributable iframe on a company domain.
- Each row carries a source URL, detection date, extraction signal and confidence. High confidence comes from structured or direct detail-page evidence. Medium confidence comes from scoped listing cards. The evidence-completeness tie-breaker is the weighted share of those extraction types among dated trailing-year records, with high weighted 1 and medium weighted 0.5. Company evidence confidence is high at 80% or above, medium with other dated activity, and limited without dated trailing-year evidence.
- Activity ranks use trailing 365 days, 90 days, 180 days, upcoming events, evidence completeness and canonical domain. A verified minimum of zero means the run has no dated evidence inside the window. Partial archives, gated recordings, localization, dynamic filters, pagination and site blocking can all lower observed counts.
- The penetration denominator is companies marked Researched. That status requires at least one accessible HTML source and either extracted webinar evidence or multiple event/resource coverage surfaces. Limited means the crawler obtained some public HTML and found insufficient webinar scope. Blocked means it obtained no usable public HTML. Partial means a global budget interrupted the company. Every status is bounded by source and page availability. Dashboard analysis reflects the active filters.

## Technology and commercial qualification

Provider signatures come from event-linked registration and recording URLs, dedicated event URLs, iframes and integration scripts. Each finding includes the provider, role, status, source URL and signal. A provider-specific registration URL confirms registration on that provider and can support an inferred host. Scores and incumbent distributions use confirmed event-platform signals for dated trailing-year or upcoming events. Multiple providers can apply to one company. Video and automation can be observed outside a webinar page and are reported independently. Wistia video script or iframe evidence does not establish a Wistia webinar, a paid subscription, or an active CRM account.

Publicly confirmed Wistia customer stories and attributable Wistia webinar usage flag accounts for exclusion. Import a CRM CSV with a domain column to enable a suppression-filtered list. Blank public customer evidence is shown as Unknown. A passed CSV match means only that the domain and its declared aliases were absent from that snapshot. The pilot had no suppression list.

Buying signals include dated promotions, inspected marketing jobs, funding announcements, recurring series, rising observed event activity and link-based fragmentation. Coverage depends on publicly accessible pages. Reviewer-supplied signals are accepted with their source and date. Role matching targets public job or leadership pages. The pipeline does not collect or infer personal contact details. Public company videos and co-hosted events from an independent source can be imported after a reviewer verifies the organizer, event identity, original event date and source. Automated crawl attribution is limited to the company domain and declared aliases.

## Opportunity points

| Component | Maximum | Default rule |
| --- | ---: | --- |
| Webinar frequency | 30 | Apply factors of 0, .20, .50, .90, 1.00, .75 and .50 to annual volumes of 0, 1–5, 6–11, 12–24, 25–60, 61–120 and 121+ respectively. |
| Workflow fragmentation | 20 | Add fractions of .35 for multiple event platforms, .30 for directly observed distinct hosting and registration on an event, .20 for separate attributed video hosting, .15 for external registration. |
| Incumbent displacement | 15 | A confirmed non-Wistia event platform earns full points for 12–60 observed annual events or half outside that band. |
| Marketing automation compatibility | 10 | A confirmed HubSpot, Marketo, Salesforce or Pardot integration earns full points. |
| Video repurposing | 10 | Add half credit each for two observed replays, a labelled recurring series, or a dated reviewed repurposing signal. Cap at the maximum. |
| Company fit | 10 | Verified 20–2,000 headcount earns full points. Enterprise earns one-quarter. Unknown and under 20 earn zero. |
| Recent signals | 5 | Add fractions of .40 for rising volume with at least two recent events, and .25 each for dated launch, funding or marketing hiring evidence within 180 days. Cap at the maximum. |

Components score zero when the company has zero dated trailing-year activity. The relative weight and cohort targets are configurable. The score is a prioritization hypothesis. It has no observed conversion or ACV calibration. Companies with stronger public visibility can receive higher scores. Inspect the individual records before drawing workflow conclusions.

## Research constraints

The crawler checks robots.txt before requesting public pages and rechecks redirect targets. Hosts with unavailable robots files other than 404 or 410 are skipped. It honors observed crawls delays and retry windows and applies its own per-host limits and request budget. Only enter sites and sources whose terms permit the intended collection. No crawler logs in, submits forms, solves CAPTCHAs, or substitutes a different client to evade a denial. Optional Playwright renders with GET requests mediated by the same fetcher and may fail on sites requiring blocked resources. LLM suggestions are separate review artifacts and never affect rankings automatically.

The pilot includes undated archives, mixed event calendars, public resource pages that require sign-in to watch, server rate limits, legacy pages and vendor headcount gaps. Digest URLs from embedded providers show an observed integration, even when the associated live delivery platform is unknown. The pilot validates that evidence can be collected and ranked. Coverage and matching still need review before scaling.

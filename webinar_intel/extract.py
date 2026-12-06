from dataclasses import dataclass, field
from datetime import date, timedelta
from difflib import SequenceMatcher
import json
import re
from urllib.parse import urljoin, urlsplit

from dateutil.parser import parse as parse_date
from lxml import html

from .models import Signal, Technology, Webinar, clean_url, domain

WEBINAR = re.compile(r"\b(webinars?|webcasts?|crowdcasts?|virtual (?:summit|conference|event)|(?:live|virtual|online) (?:demo|workshop|masterclass|training))\b", re.I)
ON_DEMAND = re.compile(r"on[ -]demand|watch (?:the |this )?(?:recording|replay)|webinar replay|recorded webinar", re.I)
EXCLUDE = re.compile(r"\b(podcast|in.person.only|in.person event|investor day|earnings call|giveaway terms|terms and conditions)\b", re.I)
SPONSOR = re.compile(r"\b(?:proud (?:to sponsor|sponsor)|sponsoring (?:this|the)|visit us at (?:booth|stand)|we are exhibiting)\b", re.I)
JOINT = re.compile(r"\b(?:co[- ]host(?:ed|ing)?|jointly hosted|in partnership with|presented in partnership|we(?:’|')ve partnered with)\b", re.I)
MONTH = r"Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?"
DATE = re.compile(rf"\b(?:20\d{{2}}-\d{{2}}-\d{{2}}|(?:{MONTH})\.?\s+\d{{1,2}}(?:st|nd|rd|th)?(?:,\s*|\s+)20\d{{2}}|\d{{1,2}}\s+(?:{MONTH})\.?\s+20\d{{2}})\b", re.I)
RECORD = re.compile(r"\b(watch (?:now|on.demand|recording|replay)|view recording|watch the (?:full )?webinar|access (?:the )?recording|replay)\b", re.I)
REGISTER = re.compile(r"\b(register|registration|save (?:your|my) (?:seat|spot)|reserve (?:your|my) (?:seat|spot)|sign up)\b", re.I)
GENERIC = re.compile(r"^(?:upcoming |on.demand |recorded |free |live |all |latest )*(?:webinars?|events?|webcasts?|crowdcasts?|videos?|resources?|page \d+)(?:\s+(?:hub|library|and webinars|& webinars|and events|& events|on demand))?$", re.I)
NON_TITLE = re.compile(r"^(?:watch|recorded:|hosted by|presented by|speakers?|related |register|join (?:us|our)|no results|start using|blog \||how to register|about (?:the|this) webinar|\d[\d,]+\+ projects)", re.I)
NAV = re.compile(r"webinar|event|on.demand|crowdcast|webcast|resource|(?:live|virtual).?demo|sitemap|youtube\.com|page[/=]\d", re.I)

PLATFORMS = {
    "Zoom": ("zoom.us", "zoom.com"), "ON24": ("on24.com",),
    "Goldcast": ("goldcast.io",), "Sequel.io": ("sequel.io",),
    "Wistia Webinars": ("webinars.wistia.com", "events.wistia.com"),
    "GoTo Webinar": ("gotowebinar.com", "gotowebinar.io", "gotowebinarweb.com"),
    "Webex": ("webex.com",), "Livestorm": ("livestorm.co",),
    "Demio": ("demio.com",), "BigMarker": ("bigmarker.com",),
    "Microsoft Teams": ("teams.microsoft.com", "teams.live.com", "events.teams.microsoft.com", "teams.cloud.microsoft"),
    "WebinarJam": ("webinarjam.com",), "BrightTALK": ("brighttalk.com",),
    "Airmeet": ("airmeet.com",), "WebinarGeek": ("webinargeek.com",),
    "Webinar.net": ("webinar.net",), "eWebinar": ("ewebinar.com",), "RingCentral Events": ("hopin.com",),
}
VIDEO = {"Vimeo": ("player.vimeo.com", "vimeo.com"), "YouTube": ("youtube.com", "youtube-nocookie.com", "youtu.be"),
         "Wistia video hosting": ("wistia.net", "wistia.com", "wi.st")}
AUTOMATION = {
    "HubSpot": ("hsforms.net", "hsforms.com", "hubspot.com", "hs-scripts.com"),
    "Marketo": ("marketo.com", "mktoweb.com", "marketo.net", "munchkin.net"),
    "Salesforce": ("salesforce.com", "force.com"),
    "Pardot": ("pardot.com",),
}
ROLES = re.compile(r"\b(Head of Demand Generation|Director of Marketing|Head of Growth|Field Marketing Manager|Events Marketing Manager|Marketing Operations Director|Customer Education Director)\b", re.I)
CATEGORIES = {
    "Continuing education": r"continuing education|\bCLE\b|\bCPE\b|education credits",
    "Virtual conferences": r"virtual (?:summit|conference)|online summit",
    "Technical training": r"hands.on|technical training|workshop|office hours",
    "Product launches": r"product launch|unveiling|new release|product announcements|what.s new",
    "Customer education": r"customer training|customer update|customer education|customer enablement|academy",
    "Product demonstrations": r"\bdemo(?:nstration)?s?\b|walkthrough",
    "Partner marketing": r"partner webinar|co.host|in partnership",
    "Demand generation": r"buying guide|buyer.s guide|business case|demand generation",
    "Thought leadership": r"trends|outlook|predictions|research findings|state of|panel discussion",
}


@dataclass
class Extracted:
    webinars: list[Webinar] = field(default_factory=list)
    technology: list[Technology] = field(default_factory=list)
    signals: list[Signal] = field(default_factory=list)
    links: list[tuple[int, str]] = field(default_factory=list)
    external_links: list[str] = field(default_factory=list)


def normalize(value):
    return re.sub(r"\s+", " ", value).strip()


def node_text(element):
    return normalize(element.text_content())


def safe_link(root, raw):
    try:
        if not raw or raw.startswith(("#", "mailto:", "tel:")):
            return None
        return clean_url(urljoin(root, raw))
    except ValueError:
        return None


def explicit_date(text):
    dates = set()
    for match in DATE.finditer(text):
        try:
            dates.add(parse_date(match.group(), fuzzy=False).date())
        except ValueError:
            continue
    return next(iter(dates)) if len(dates) == 1 else None


def find_date(node, text):
    # Publication metadata is excluded. Event markup and explicitly labelled dates win.
    marked = node.xpath(".//*[@itemprop='startDate']/@content | .//*[@itemprop='startDate']/@datetime")
    if marked:
        return explicit_date(" ".join(marked))
    labelled = re.findall(
        rf"(?:original(?:ly aired| broadcast)|aired(?: on)?|event date|webinar date|live on|recorded(?: on)?|held on|\bdate)\s*[:–-]?\s*.{{0,20}}?({DATE.pattern})",
        text, re.I,
    )
    if labelled:
        return explicit_date(" ".join(labelled))
    if re.search(r"written by|published|posted on|last updated", text[:400], re.I):
        return None
    dates = []
    for el in node.xpath(".//time | .//span | .//p | .//div | .//strong | .//h4 | .//td | .//li"):
        snippet = node_text(el)
        if 9 <= len(snippet) <= 110 and DATE.search(snippet):
            match = DATE.search(snippet)
            before, after = snippet[:match.start()].strip(), snippet[match.end():].strip()
            if ((not before or re.fullmatch(r"(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday|Date:?|Recorded:?|On[- ]demand\s*[•·]|Upcoming\s*[•·]|Live\s*[•·])\s*,?", before, re.I))
                    and (not after or re.match(r"^[|–—-]|^at\b|^\d{1,2}[: ]\d{2}|^[•·,]", after, re.I))):
                dates.append(el.get("datetime") or match.group())
    return explicit_date(" ".join(dates))


def platform(url, signatures):
    host = domain(url)
    return next((name for name, hosts in signatures.items()
                 if any(host == suffix or host.endswith("." + suffix) for suffix in hosts)), None)


def webinar_platform(url):
    if platform(url, {"Wistia": ("wistia.com",)}) and re.search(
            r"/live/events/[^/]+", urlsplit(url).path, re.I):
        return "Wistia Webinars"
    return platform(url, PLATFORMS)


def event_action(url, text):
    if RECORD.search(text) or ON_DEMAND.search(text):
        return "recording"
    if REGISTER.search(text):
        return "registration"
    return None


def detect_tech(node, source, company, title=None, event=False):
    rows = []
    for el in node.xpath(".//iframe[@src] | .//script[@src] | .//a[@href] | .//form[@action] | .//*[@data-src]"):
        attr = next((k for k in ("src", "href", "action", "data-src") if el.get(k)), None)
        url = safe_link(source, el.get(attr)) if attr else None
        if not url:
            continue
        label = node_text(el) if el.tag == "a" else ""
        path = urlsplit(url).path.lower()
        purpose = event_action(url, label)
        webinar = webinar_platform(url)
        automation = platform(url, AUTOMATION)
        video = platform(url, VIDEO)
        found = []
        if webinar and event:
            generic = path in {"", "/", "/home"} or "sharer" in path or "/share" in path
            webinar_path = re.search(r"/(?:webinar|webinars?|ev|evj|event|events|join|j|register|session|live|meeting|weblink|w|wcc|rec|attendee|replay|webcast)(?:/|$)|/eventRegistration", path, re.I)
            if not generic and (purpose or webinar_path or (el.tag == "iframe" and webinar in {"ON24", "Goldcast", "Sequel.io", "Wistia Webinars"} and len(path.strip("/")) > 8)):
                role = "recording" if purpose == "recording" else "registration" if (purpose == "registration" or "register" in path or "registration" in path) else "hosting"
                found.append((webinar, role, "confirmed"))
                if role == "registration" and webinar in {"Zoom", "ON24", "Goldcast", "GoTo Webinar", "Microsoft Teams", "Livestorm", "Demio", "BigMarker", "Wistia Webinars", "Webex", "Sequel.io"}:
                    found.append((webinar, "hosting", "inferred"))
        if automation and el.tag in {"iframe", "script", "form"}:
            found.append((automation, "marketing automation", "confirmed"))
        if video and not webinar and (el.tag in {"iframe", "script"} or (event and purpose == "recording")):
            if el.tag != "script" or video == "Wistia video hosting":
                found.append((video, "video hosting", "confirmed"))
        for name, role, status in found:
            rows.append(Technology(company_domain=company.domain, technology=name, role=role,
                                   status=status, source_url=source, signal=f"{el.tag}[{attr}] {url}", webinar_title=title))
    for script in node.xpath(".//script[not(@src)]/text()"):
        for token, tech in (("hbspt.forms.create", "HubSpot"), ("MktoForms2.loadForm", "Marketo"),
                            ("Wistia.embed", "Wistia video hosting")):
            if token in script and len(script) < 180_000:
                role = "video hosting" if tech == "Wistia video hosting" else "marketing automation"
                rows.append(Technology(company_domain=company.domain, technology=tech, role=role,
                                       status="confirmed", source_url=source, signal=f"inline script {token}", webinar_title=title))
    return list({row.model_dump_json(): row for row in rows}.values())


def structured_events(root):
    def walk(obj):
        if isinstance(obj, list):
            for item in obj:
                yield from walk(item)
        elif isinstance(obj, dict):
            types = obj.get("@type", [])
            if isinstance(types, str):
                types = [types]
            if any(t.rsplit("/", 1)[-1].endswith("Event") for t in types):
                yield obj
            for key in ("@graph", "itemListElement", "item", "hasPart"):
                if key in obj:
                    yield from walk(obj[key])
    for script in root.xpath("//script[@type='application/ld+json']/text()"):
        try:
            yield from walk(json.loads(script))
        except (ValueError, RecursionError):
            continue


def title_clean(title, company):
    title = normalize(title)
    title = re.sub(r"^(?:live |on[- ]demand |recorded )?webinar\s*[:|–-]\s*", "", title, flags=re.I)
    title = re.sub(rf"\s*\|\s*{re.escape(company.name)}(?:®)?$", "", title, flags=re.I)
    return title.strip()


def webinar_record(company, title, source, today, context, node, when, confidence, evidence, detail=None):
    title = title_clean(title, company)
    if (len(title) < 5 or len(title) > 300 or GENERIC.fullmatch(title)
            or EXCLUDE.search(title) or EXCLUDE.search(context[:350]) or NON_TITLE.search(title)
            and not re.match(r"Watch (?:How|Why|What|Our)\b", title, re.I)
            or SPONSOR.search(context[:700]) and not JOINT.search(context[:700])):
        return None, []
    if re.search(r"webinar series|webinar library|webinars and events|on-demand webinars|watch our webinars|\bwebinars$|^all webinars|^upcoming webinars|keynote:|on demand sessions", title, re.I):
        return None, []
    tech = detect_tech(node, source, company, title, event=True)
    recording = registration = None
    for el in node.xpath(".//a[@href] | .//iframe[@src]"):
        link = safe_link(source, el.get("href") or el.get("src"))
        if not link:
            continue
        label = node_text(el)
        purpose = event_action(link, label)
        if purpose == "registration" and not registration:
            registration = link
        if purpose == "recording" and not recording:
            recording = link
        if el.tag == "iframe" and ON_DEMAND.search(context) and platform(link, VIDEO) and not recording:
            recording = link
    on_demand = bool(recording or ON_DEMAND.search(context[:1800]))
    if not registration and not on_demand and REGISTER.search(context[:3000]):
        registration = source
    if not recording and on_demand and confidence == "High":
        recording = source
    hosting = next((t.technology for t in tech if t.role == "hosting" and t.status == "confirmed"), None)
    registered = next((t.technology for t in tech if t.role == "registration"), None)
    embedded = company.owns(source) and any(
        t.role in {"video hosting", "recording", "hosting"} and t.signal.startswith("iframe[") for t in tech
    )
    description = next((node_text(p) for p in node.xpath(".//p") if len(node_text(p)) >= 50), "")
    labelled_series = re.search(r"(?:webinar series|series)\s*[:–]\s*([^|•]{4,65})", context[:700], re.I)
    episode = re.match(r"(.{4,70}?)\s*(?::|[-–])?\s+(?:episode|ep\.)\s*\d+", title, re.I)
    series = normalize((labelled_series or episode).group(1)) if labelled_series or episode else None
    return Webinar(company_domain=company.domain, title=title, event_date=when,
                   registration_url=registration, recording_url=recording, description=description[:420],
                   category=next((name for name, pattern in CATEGORIES.items()
                                  if re.search(pattern, title + " " + description, re.I)), "Unclassified"),
                   hosting_platform=hosting, registration_platform=registered,
                   source_url=source, event_page_url=detail, date_discovered=today, confidence=confidence, embedded=embedded,
                   on_demand=on_demand, evidence=evidence[:220],
                   host_relationship="Jointly hosted" if JOINT.search(context[:1800]) else "Company-hosted",
                   series=series), tech


def is_individual_url(url):
    path = urlsplit(url).path.strip("/").lower()
    return bool(not re.search(r"(?:^|/)(?:page/\d+|hub|webinars?|events?|resources|on[-_]demand|webcasts?|crowdcasts?)$", path)
                and not re.search(r"/(?:author|tag|category)/", path))


def extract(source, content, company, today):
    result = Extracted()
    if not company.owns(source) or not content.strip():
        return result
    root = html.fromstring(content.decode("utf-8", errors="replace"))
    for node in root.xpath("//header | //footer | //nav | //aside | //noscript | //style"):
        if node.getparent() is not None:
            node.drop_tree()
    mains = root.xpath("//main | //*[@role='main'] | //body")
    main = next((n for n in mains if n.tag == "main" or n.get("role") == "main"), mains[0] if mains else root)
    h1 = main.xpath(".//h1")
    page_title = node_text(h1[0]) if h1 else ""
    text = normalize(" ".join(main.xpath(".//text()[not(ancestor::script)]")))
    heading_pos = text.find(page_title) if page_title else 0
    lead = text[max(0, heading_pos - 55):max(0, heading_pos) + 2200]
    events = list(structured_events(root))
    headings = main.xpath(".//h2 | .//h3 | .//h4")
    native = []
    output = {}

    def add(title, url, context, node, when, certainty, evidence, detail=None):
        webinar, tech = webinar_record(company, title, url, today, context, node, when, certainty, evidence, detail)
        if webinar:
            key = (webinar.title.casefold(), webinar.event_date)
            if key not in output:
                output[key] = webinar
                result.technology.extend(tech)
            return True
        return False

    for item in events:
        name = item.get("name")
        details = item.get("description")
        if not isinstance(name, str):
            continue
        context = normalize(name + " " + (details if isinstance(details, str) else ""))
        attendance = str(item.get("eventAttendanceMode", ""))
        organizer = item.get("organizer")
        if isinstance(organizer, dict) and isinstance(organizer.get("url"), str):
            organizer_url = safe_link(source, organizer["url"])
            if organizer_url and not company.owns(organizer_url) and not JOINT.search(context):
                continue
        if "EventCancelled" in str(item.get("eventStatus", "")) or "OfflineEventAttendanceMode" in attendance:
            continue
        if not (WEBINAR.search(context) or (WEBINAR.search(source) and "OnlineEventAttendanceMode" in attendance)):
            continue
        when = explicit_date(str(item.get("startDate")))
        if add(name, source, context, main, when, "High", "Public Event structured data: " + context):
            native.append(name)

    for heading in headings:
        title = node_text(heading)
        if (GENERIC.fullmatch(title) or len(title) < 8
                or NON_TITLE.search(title) and not re.match(r"Watch (?:How|Why|What|Our)\b", title, re.I)):
            continue
        if EXCLUDE.search(page_title):
            continue
        if is_individual_url(source) and not re.search(r"/(?:events|webinars|resources)/[^/]+/?$", source) and not WEBINAR.search(source):
            continue
        for parent in list(heading.iterancestors())[:5]:
            if parent is main or parent.tag in {"body", "html"}:
                break
            if len(parent.xpath(".//h2 | .//h3 | .//h4")) > 2:
                break
            snippet = normalize(" ".join(parent.xpath(".//text()[not(ancestor::script)]")))
            if len(snippet) > 650 or EXCLUDE.search(snippet[:350]):
                break
            links = [safe_link(source, href) for href in parent.xpath(".//a/@href")]
            links += [safe_link(source, href) for href in heading.xpath("./ancestor::a[1]/@href")]
            relevant = next((link for link in links if link and link != source
                             and (company.owns(link) or webinar_platform(link)) and is_individual_url(link)), None)
            marker = WEBINAR.search(snippet) or (WEBINAR.search(source) and (ON_DEMAND.search(snippet) or RECORD.search(snippet) or REGISTER.search(snippet) or re.search(r"\bCLE\b", snippet)))
            when = find_date(parent, snippet)
            if title == page_title or (is_individual_url(source) and page_title and
                    not GENERIC.fullmatch(page_title) and not relevant
                    and not re.search(r"hub|library|webinars$|\bevents$", page_title, re.I)):
                continue
            if marker and (when or (relevant and ON_DEMAND.search(snippet))):
                prefix = "Official listing: "
                evidence = snippet
                if when:
                    evidence = f"{when.isoformat()} | {title} | {snippet}"
                if add(title, source, snippet, parent, when, "Medium", prefix + evidence, relevant):
                    if relevant and company.owns(relevant):
                        result.links.append((1, relevant))
                break

    if page_title and not native and is_individual_url(source) and len(output) < 2:
        meta = " ".join(root.xpath("//meta[@name='description']/@content | //meta[@property='og:description']/@content"))
        marker = WEBINAR.search(page_title + " " + meta + " " + lead[:1100])
        if not marker and WEBINAR.search(source) and not re.search(r"/(?:blog|news|press)/", source):
            marker = bool(re.search(r"sign in to watch|watch now|watch on demand|registration|recorded:", lead, re.I))
        has_cta = REGISTER.search(lead) or ON_DEMAND.search(lead) or RECORD.search(lead)
        when = find_date(main, lead)
        # In a gated replay library the displayed publication date can also
        # be the event date. Require a broadcast label before dating the event.
        if re.search(r"\b(?:sign in|log in) to watch\b", lead[:500], re.I) and not re.search(
                r"\b(?:aired|recorded|original broadcast|event date|webinar date|held on)\b", lead[:600], re.I):
            when = None
            has_cta = True
        excluded = bool(re.search(r"\b(?:cancelled|canceled|in-person only|in person only|visit us at booth|sponsor(?:ing|s) this event)\b", lead[:650], re.I)
                        or (re.search(r"/(?:blog|news|press)/", urlsplit(source).path)
                            and not re.search(r"join us|register|watch (?:the|on.demand)|we (?:hosted|are hosting)", lead[:850], re.I)))
        if marker and (has_cta or when) and not excluded and not GENERIC.fullmatch(page_title):
            if not any(w.event_date == when and title_key(w.title) == title_key(page_title)
                       for w in output.values()) or when:
                add(page_title, source, lead, main, when, "High",
                    "Official detail page: " + (f"{when.isoformat()} | " if when else "") + lead, source)
            if when:
                output = {key: w for key, w in output.items()
                          if w.confidence == "High" or w.event_date != when or (w.event_page_url and
                             webinar_platform(w.event_page_url) and title_key(w.title) != title_key(page_title))}


    result.webinars = list(output.values())
    if re.search(r"hosted by:\s*" + re.escape(company.name) + r"\s*(?:\+|×|and)\s*\w", lead[:900], re.I):
        for webinar in result.webinars:
            webinar.host_relationship = "Jointly hosted"
    if len(result.webinars) > 1 and re.search(r"series", lead[:650], re.I):
        series_label = re.search(r"new (.{4,55}? series)\b", lead[:650], re.I)
        if series_label:
            for webinar in result.webinars:
                webinar.series = webinar.series or series_label.group(1)
    result.technology.extend(detect_tech(root, source, company))
    if re.search(r"/(?:careers|jobs|about|team|leadership)(?:/|$)", urlsplit(source).path):
        for role in set(ROLES.findall(text[:25000])):
            result.signals.append(Signal(company_domain=company.domain, kind="public buyer role", source_url=source,
                                         evidence=role, role=role))
    first = normalize(page_title + " " + text[:800])
    event_date = next((r.event_date for r in result.webinars if r.event_date), None)
    if event_date and any(r.category == "Product launches" for r in result.webinars):
        result.signals.append(Signal(company_domain=company.domain, kind="product launch", source_url=source,
                                     evidence=page_title, observed_date=event_date))
    if re.search(r"/(?:careers|jobs|news|press|blog)(?:/|$)", urlsplit(source).path):
        for kind, pattern in (("marketing hiring", r"apply (?:now|for)|job openings"),
                              ("funding", r"(?:raises|raised|secures|secured|announces).{0,65}(?:funding|investment|series [a-z])")):
            match = re.search(pattern, first, re.I)
            if match and (kind != "marketing hiring" or ROLES.search(first)):
                result.signals.append(Signal(company_domain=company.domain, kind=kind, source_url=source,
                                             evidence=first[:220], observed_date=explicit_date(first)))
    for anchor in root.xpath("//a[@href]"):
        link = safe_link(source, anchor.get("href"))
        if not link or link == source:
            continue
        label = node_text(anchor)
        if not company.owns(link):
            if (platform(link, VIDEO) == "YouTube" and
                    (WEBINAR.search(label) or RECORD.search(label) or result.webinars and
                     urlsplit(link).path.startswith(("/@", "/channel/", "/watch")))):
                result.external_links.append(link)
            continue
        path = urlsplit(link).path
        if re.search(r"\.(?:pdf|zip|png|jpeg|jpg|svg|css|js|mp4|ics)$|/(?:author|tag)/", path, re.I):
            continue
        if (re.search(r"/(?:careers|jobs|news|press)/", path) and re.search(r"funding|raises|demand gen|marketing manager", label, re.I)):
            result.links.append((3, link))
        if NAV.search(path + " " + label[:150]):
            priority = 2 if WEBINAR.search(path + " " + label[:160]) else 4
            if re.search(r"/(?:webinar|webinars|webcast|crowdcasts?)/[^/]+", path) and is_individual_url(link):
                priority = 1
            result.links.append((priority, link))
    return result


def title_key(text):
    text = re.sub(r"\b(?:on demand|recording|replay|live webinar|webinar)\b", " ", text.casefold().replace("-", " "))
    return " ".join(re.findall(r"\w+", text))


def deduplicate(webinars):
    # Two dated same-title broadcasts can be separate. An undated replay can
    # enrich a uniquely matching event without adding to the confirmed count.
    groups = []
    ordered = sorted(webinars, key=lambda w: (w.event_date is None, w.confidence != "High",
                                              w.event_date or date.max, w.title.casefold(), w.source_url))
    for row in ordered:
        key = title_key(row.title)
        matches = []
        for group in groups:
            if group[0].company_domain != row.company_domain:
                continue
            known_dates = {w.event_date for w in group if w.event_date}
            if row.event_date and known_dates and row.event_date not in known_dates:
                continue
            other = title_key(group[0].title)
            same_url = bool(row.event_page_url and any(row.event_page_url == w.event_page_url for w in group))
            same_registration = bool(row.registration_url and any(row.registration_url == w.registration_url for w in group)
                                     and webinar_platform(row.registration_url))
            prefix = len(min(key, other, key=len).split()) >= 4 and (key.startswith(other + " ") or other.startswith(key + " "))
            same_title = key == other or (row.event_date in known_dates and (
                prefix or (len(key.split()) >= 5 and SequenceMatcher(None, key, other).ratio() >= .93)
            ))
            if same_title or same_registration or same_url:
                matches.append(group)
        if len(matches) == 1:
            matches[0].append(row)
        elif not matches or row.event_date:
            groups.append([row])
    merged = []
    for group in groups:
        base = group[0]
        updates = {}
        for field in ("event_date", "recording_url", "registration_url", "hosting_platform",
                      "registration_platform", "series", "description", "event_page_url"):
            updates[field] = next((getattr(w, field) for w in group if getattr(w, field)), getattr(base, field))
        updates.update(source_urls=sorted({w.source_url for w in group}),
                       date_discovered=min(w.date_discovered for w in group),
                       embedded=any(w.embedded for w in group), on_demand=any(w.on_demand for w in group),
                       host_relationship="Jointly hosted" if any(w.host_relationship == "Jointly hosted" for w in group) else base.host_relationship)
        merged.append(base.model_copy(update=updates))
    return merged

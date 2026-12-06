from datetime import date
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
import ipaddress
import re

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


def public_url(value: str) -> str:
    parsed = urlsplit(value.strip())
    host = parsed.hostname or ""
    if (parsed.scheme not in {"http", "https"} or "." not in host
        or parsed.username is not None or parsed.password is not None
        or parsed.port not in {None, 80, 443}
        or host.endswith((".local", ".internal", ".localhost", ".test", ".onion"))
        or not re.fullmatch(r"[a-z0-9.-]+", host)):
        raise ValueError("Expected a public HTTP(S) URL")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return value.strip()
    raise ValueError("IP literal destinations are unsupported")


def domain(value: str) -> str:
    host = urlsplit(public_url(value if "://" in value else f"https://{value}")).hostname
    return host.removeprefix("www.")


def clean_url(url: str) -> str:
    parts = urlsplit(public_url(url))
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
             if not k.lower().startswith("utm_") and k.lower() not in {"gclid", "fbclid", "mkt_tok"}]
    return urlunsplit((parts.scheme, parts.netloc.lower(), parts.path or "/", urlencode(query), ""))


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Company(Model):
    domain: str
    name: str = Field(min_length=1)
    cohort: str
    subvertical: str
    source_url: str
    employee_count: int | None = Field(default=None, ge=1)
    employee_source_url: str | None = None
    aliases: list[str] = Field(default_factory=list)
    public_wistia_customer_url: str | None = None

    _domain = field_validator("domain")(domain)
    _source = field_validator("source_url", "employee_source_url", "public_wistia_customer_url")(lambda v: public_url(v) if v else None)

    @model_validator(mode="after")
    def company_size_needs_source(self):
        if self.employee_count and not self.employee_source_url:
            raise ValueError("employee_count requires employee_source_url")
        self.aliases = [domain(alias) for alias in self.aliases]
        return self

    def owns(self, url: str) -> bool:
        host = domain(url)
        return any(host == candidate or host.endswith("." + candidate)
                   for candidate in [self.domain, *self.aliases])


class Webinar(Model):
    company_domain: str
    title: str = Field(min_length=5, max_length=300)
    event_date: date | None = None
    registration_url: str | None = None
    recording_url: str | None = None
    event_page_url: str | None = None
    description: str = ""
    category: str = "Unclassified"
    hosting_platform: str | None = None
    registration_platform: str | None = None
    source_url: str
    source_urls: list[str] = Field(default_factory=list)
    date_discovered: date
    confidence: str
    host_relationship: str = "Company-hosted"
    series: str | None = None
    embedded: bool = False
    on_demand: bool = False
    evidence: str

    _source = field_validator("source_url", "registration_url", "recording_url", "event_page_url")(lambda v: public_url(v) if v else None)
    _sources = field_validator("source_urls")(lambda v: [public_url(u) for u in v])


class Technology(Model):
    company_domain: str
    technology: str
    role: str
    status: str
    source_url: str
    signal: str
    webinar_title: str | None = None


class Signal(Model):
    company_domain: str
    kind: str
    source_url: str
    evidence: str
    observed_date: date | None = None
    role: str | None = None


class Cohort(Model):
    target: int = Field(default=500, ge=1)
    subverticals: list[str]


class Budget(Model):
    concurrency: int = Field(default=8, ge=1, le=40)
    per_host_seconds: float = Field(default=1, gt=0)
    pages_per_company: int = Field(default=18, ge=1)
    requests: int = Field(default=1500, ge=1)
    searches: int = Field(default=0, ge=0)
    searches_per_company: int = Field(default=4, ge=0)
    render_pages: int = Field(default=0, ge=0)
    max_bytes: int = Field(default=3_000_000, ge=1000)
    cache_days: int = Field(default=7, ge=0)
    refresh_days: int = Field(default=7, ge=0)
    retries: int = Field(default=2, ge=0, le=5)
    timeout: float = Field(default=12, gt=0)
    lookback_days: int = Field(default=550, ge=365)


class SearchConfig(Model):
    provider: str = "brave"
    key_env: str = "BRAVE_SEARCH_API_KEY"
    discovery: bool = True
    webinars: bool = True


class Scoring(Model):
    frequency: int = Field(default=30, ge=0)
    fragmentation: int = Field(default=20, ge=0)
    displacement: int = Field(default=15, ge=0)
    compatibility: int = Field(default=10, ge=0)
    repurposing: int = Field(default=10, ge=0)
    fit: int = Field(default=10, ge=0)
    signals: int = Field(default=5, ge=0)

    @model_validator(mode="after")
    def total(self):
        if sum(self.model_dump().values()) != 100:
            raise ValueError("Opportunity scoring weights must total 100")
        return self


class Config(Model):
    cohorts: dict[str, Cohort]
    budget: Budget = Field(default_factory=Budget)
    search: SearchConfig = Field(default_factory=SearchConfig)
    scoring: Scoring = Field(default_factory=Scoring)

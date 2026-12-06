from contextlib import contextmanager
from datetime import date, datetime, timezone
import json
from pathlib import Path
import sqlite3


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class State:
    def __init__(self, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS companies(domain TEXT PRIMARY KEY, data TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS pages(
            url TEXT PRIMARY KEY, final_url TEXT NOT NULL, status INTEGER NOT NULL,
            body BLOB NOT NULL, checked_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS observations(
            domain TEXT NOT NULL REFERENCES companies(domain), url TEXT NOT NULL,
            checked_at TEXT NOT NULL, webinars TEXT NOT NULL, technology TEXT NOT NULL,
            signals TEXT NOT NULL, PRIMARY KEY(domain, url)
        );
        CREATE TABLE IF NOT EXISTS checkpoints(
            domain TEXT PRIMARY KEY REFERENCES companies(domain), status TEXT NOT NULL,
            pages INTEGER NOT NULL, checked_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS research_errors(
            domain TEXT NOT NULL, stage TEXT NOT NULL, url TEXT NOT NULL, detail TEXT NOT NULL,
            first_seen TEXT NOT NULL, last_seen TEXT NOT NULL, resolved INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(domain, stage, url)
        );
        CREATE TABLE IF NOT EXISTS external_candidates(
            domain TEXT NOT NULL REFERENCES companies(domain), url TEXT NOT NULL,
            source_url TEXT NOT NULL, reason TEXT NOT NULL, discovered_at TEXT NOT NULL,
            PRIMARY KEY(domain, url)
        );
        CREATE TABLE IF NOT EXISTS searches(
            provider TEXT NOT NULL, query TEXT NOT NULL, data TEXT NOT NULL,
            checked_at TEXT NOT NULL, PRIMARY KEY(provider, query)
        );
        """)

    @contextmanager
    def transaction(self):
        with self.db:
            yield

    def company(self, company):
        with self.transaction():
            self.db.execute("INSERT OR IGNORE INTO companies VALUES (?,?)",
                            (company.domain, company.model_dump_json()))

    def save_company(self, company):
        with self.transaction():
            self.db.execute("""INSERT INTO companies VALUES (?,?)
                            ON CONFLICT(domain) DO UPDATE SET data=excluded.data""",
                            (company.domain, company.model_dump_json()))

    def rows(self, table):
        allowed = {"companies", "observations", "checkpoints", "research_errors", "external_candidates"}
        if table not in allowed:
            raise ValueError("Invalid table")
        return self.db.execute(f"SELECT * FROM {table}").fetchall()

    def cache(self, url):
        return self.db.execute("SELECT * FROM pages WHERE url=?", (url,)).fetchone()

    def save_cache(self, url, final, status, body):
        with self.transaction():
            self.db.execute("INSERT OR REPLACE INTO pages VALUES (?,?,?,?,?)",
                            (url, final, status, body, timestamp()))

    def cached_search(self, provider, query):
        return self.db.execute("SELECT * FROM searches WHERE provider=? AND query=?",
                               (provider, query)).fetchone()

    def save_search(self, provider, query, results):
        with self.transaction():
            self.db.execute("INSERT OR REPLACE INTO searches VALUES (?,?,?,?)",
                            (provider, query, json.dumps(results), timestamp()))

    def observe(self, domain, url, webinars, technology, signals):
        def dump(items):
            return json.dumps([item.model_dump(mode="json") for item in items])

        with self.transaction():
            prior = self.db.execute("SELECT webinars FROM observations WHERE domain=? AND url=?",
                                    (domain, url)).fetchone()
            if prior:
                dates = {(w["title"], w.get("event_date")): w["date_discovered"]
                         for w in json.loads(prior["webinars"])}
                for webinar in webinars:
                    earliest = dates.get((webinar.title, webinar.event_date.isoformat() if webinar.event_date else None))
                    if earliest:
                        webinar.date_discovered = min(webinar.date_discovered, date.fromisoformat(earliest))
            self.db.execute("INSERT OR REPLACE INTO observations VALUES (?,?,?,?,?,?)",
                            (domain, url, timestamp(), dump(webinars), dump(technology), dump(signals)))

    def checkpoint(self, domain, status, pages):
        with self.transaction():
            self.db.execute("INSERT OR REPLACE INTO checkpoints VALUES (?,?,?,?)",
                            (domain, status, pages, timestamp()))

    def error(self, domain, stage, url, detail):
        now = timestamp()
        with self.transaction():
            self.db.execute("""
                INSERT INTO research_errors VALUES (?,?,?,?,?,?,0)
                ON CONFLICT(domain,stage,url) DO UPDATE SET detail=excluded.detail,
                last_seen=excluded.last_seen,resolved=0
                """, (domain, stage, url, detail, now, now))

    def resolve(self, domain, stage, url):
        with self.transaction():
            self.db.execute("UPDATE research_errors SET resolved=1 WHERE domain=? AND stage=? AND url=?",
                            (domain, stage, url))

    def external_candidate(self, domain, url, source_url, reason):
        with self.transaction():
            self.db.execute("INSERT OR IGNORE INTO external_candidates VALUES (?,?,?,?,?)",
                            (domain, url, source_url, reason, timestamp()))

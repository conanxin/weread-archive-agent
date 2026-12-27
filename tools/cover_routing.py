"""Order independent cover jobs using local aggregate observations only."""
from contextlib import closing
import re
import sqlite3
import time
from threading import Lock


def category(info):
    title = info["title"]
    if re.search(r"\d{4}年第?\d+期|期刊|季刊", title):
        return "serial"
    if re.search(r"套装|合集|全\d+册", title):
        return "collection"
    if not info["isbn"]:
        return "unnumbered"
    return "subtitle" if "：" in title else "book"


class Routing:
    def __init__(self, folder, info, live):
        self.kind = category(info)
        self.press = info["publisher"]
        self.db = folder.parent / ".cover-routes.sqlite" if live else None
        self.stats = {}
        self.order = []
        if self.db:
            try:
                with closing(sqlite3.connect(self.db, timeout=.4)) as db:
                    db.execute("""CREATE TABLE IF NOT EXISTS rates (
                        press TEXT, kind TEXT, channel TEXT, attempts INTEGER,
                        hits INTEGER, elapsed REAL, PRIMARY KEY(press,kind,channel))""")
                    for key, n, hits, elapsed in db.execute("""
                        SELECT channel,sum(attempts),sum(hits),sum(elapsed) FROM rates
                        WHERE kind=? OR press=? GROUP BY channel""", (self.kind, self.press)):
                        self.stats[key] = n, hits, elapsed
            except sqlite3.Error:
                self.db = None

    def score(self, key):
        prior = {"cloud": .5, "main_title": .38, "publisher": .85, "douban": .25,
                 "paper": .25, "serial": .8, "hint": .9, "custom": .6}.get(key, .1)
        n, hits, elapsed = self.stats.get(key, (0, 0, 0))
        return (hits + 3 * prior) / (elapsed + 3 + .25 * n)

    def submit(self, pool, jobs):
        # Launch by expected return, collect in canonical order for stable ties.
        def run(key, fn):
            start = time.perf_counter()
            row, data = fn()
            row.update(channel=key, seconds=round(time.perf_counter()-start, 3))
            return row, data

        futures = {}
        for idx in sorted(range(len(jobs)), key=lambda i: -self.score(jobs[i][0])):
            key, fn = jobs[idx]
            self.order.append(key)
            futures[idx] = pool.submit(run, key, fn)
        return [futures[i] for i in range(len(jobs))]

    def record(self, rows):
        if not self.db:
            return
        samples = [(self.press, self.kind, r["channel"], int(r["status"] == "MATCH"), r["seconds"])
                   for r in rows if "channel" in r and r["status"] != "DOUBAN_COOLDOWN"]
        try:
            with closing(sqlite3.connect(self.db, timeout=.4)) as db, db:
                db.executemany("""INSERT INTO rates VALUES(?,?,?,1,?,?)
                    ON CONFLICT(press,kind,channel) DO UPDATE SET
                    attempts=attempts+1,hits=hits+excluded.hits,elapsed=elapsed+excluded.elapsed""",
                    samples)
        except sqlite3.Error:
            pass


# Temporary failures only. A valid empty result is not an outage.

_guard = Lock()
_failures = {}


def paused(channel):
    with _guard:
        return _failures.get(channel, (0, 0))[1] > time.monotonic()


def observe(channel, status):
    with _guard:
        if status not in ("SEARCH_UNAVAILABLE", "REDIRECT_OR_VERIFICATION", "ReadTimeout"):
            _failures.pop(channel, None)
            return
        count = _failures.get(channel, (0, 0))[0] + 1
        _failures[channel] = (0, time.monotonic()+300) if count >= 3 else (count, 0)

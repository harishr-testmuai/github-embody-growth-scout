#!/usr/bin/env python3
"""Find GitHub repos that list TestMu Embody's competitors but not Embody.

Step 1 of the growth scout: search only. It reads the outreach sheet (CSV
export) to skip repos already there, searches GitHub, checks each new repo's
README and writes candidates.csv in the sheet's column order. It posts nothing
and opens no pull requests.

Usage:
    python3 scout.py --sheet outreach.csv [--out candidates.csv]
                     [--lists-only] [--workers N] [--max-queries N]
                     [--max-repos N] [--query Q ...]

Set GITHUB_TOKEN (read-only, no repo permissions needed) for 30 searches a
minute and 5,000 API calls an hour. Without it GitHub allows 10 and 60.
"""

import argparse
import csv
import itertools
import json
import os
import re
import ssl
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

API = "https://api.github.com"
SHEET_COLUMNS = [
    "Owner", "Status", "Wave", "Submitted on", "Live URL", "Link type",
    "Domain/URL", "Contact", "tierA", "rank", "competitors", "Source",
    "Opportunity", "Category", "Notes",
]
REPO_IN_TEXT = re.compile(r"github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)")
HEADING = re.compile(r"^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
LINK = re.compile(r"\[([^\]]+)\]\(([^)\s]+)")
CONTRIBUTING_PATHS = ["CONTRIBUTING.md", ".github/CONTRIBUTING.md", "contributing.md"]


# ---------------------------------------------------------------- GitHub API

def tls_context():
    """Python.org builds on macOS ship without root certificates: use the system's."""
    ctx = ssl.create_default_context()
    if not ctx.get_ca_certs() and os.path.exists("/etc/ssl/cert.pem"):
        ctx.load_verify_locations("/etc/ssl/cert.pem")
    return ctx


def default_opener():
    ctx = tls_context()
    return lambda req, timeout: urllib.request.urlopen(req, timeout=timeout, context=ctx)


class GitHub:
    def __init__(self, token=None, opener=None):
        self.token = token
        self.opener = opener or default_opener()
        self.search_gap = 2.1 if token else 6.5  # stays under the search limit
        self._last_search = 0.0

    def _get(self, path, accept="application/vnd.github+json"):
        url = path if path.startswith("http") else API + path
        headers = {"Accept": accept, "User-Agent": "github-embody-growth-scout",
                   "X-GitHub-Api-Version": "2022-11-28"}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        for attempt in range(4):
            try:
                with self.opener(urllib.request.Request(url, headers=headers), timeout=30) as r:
                    return r.read()
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    return None
                if e.code in (403, 429) and attempt < 3:
                    reset = e.headers.get("x-ratelimit-reset")
                    retry = e.headers.get("retry-after")
                    wait = int(retry) if retry else (
                        max(1, int(reset) - int(time.time()) + 1) if reset else 60)
                    if wait > 900:
                        raise RuntimeError(f"rate limit resets in {wait}s; try later or set GITHUB_TOKEN")
                    log(f"rate limited, waiting {wait}s")
                    time.sleep(wait)
                    continue
                if e.code >= 500 and attempt < 3:
                    time.sleep(2 ** attempt)
                    continue
                raise
            except urllib.error.URLError:
                if attempt < 3:
                    time.sleep(2 ** attempt)
                    continue
                raise
        return None

    def search_repos(self, query, per_page=100):
        gap = self.search_gap - (time.time() - self._last_search)
        if gap > 0:
            time.sleep(gap)
        self._last_search = time.time()
        q = urllib.parse.urlencode({"q": query, "sort": "stars", "order": "desc", "per_page": per_page})
        body = self._get(f"/search/repositories?{q}")
        return json.loads(body)["items"] if body else []

    def readme(self, full_name):
        body = self._get(f"/repos/{full_name}/readme", accept="application/vnd.github.raw")
        return body.decode("utf-8", "replace") if body else ""

    def file(self, full_name, path):
        body = self._get(f"/repos/{full_name}/contents/{path}", accept="application/vnd.github.raw")
        return body.decode("utf-8", "replace") if body else ""


def log(msg):
    print(msg, file=sys.stderr, flush=True)


# ------------------------------------------------------------------- the sheet

def known_repos(sheet_path):
    """Every owner/repo mentioned anywhere in the sheet, lower case."""
    seen = set()
    with open(sheet_path, encoding="utf-8", newline="") as f:
        for row in csv.reader(f):
            for cell in row:
                for owner, repo in REPO_IN_TEXT.findall(cell):
                    seen.add(normalise(f"{owner}/{repo}"))
    return seen


def normalise(full_name):
    name = full_name.lower().strip().rstrip(".")
    return name[:-4] if name.endswith(".git") else name


# --------------------------------------------------------------- the searches

def build_queries(config):
    """Two competitors in one README, then one competitor in a list-tagged repo."""
    terms = config["search_terms"]
    queries = [f"{a} {b} in:readme" for a, b in itertools.combinations(terms, 2)]
    queries += [f"{t} in:readme topic:{topic}" for t in terms for topic in config["list_topics"]]
    return queries


# ------------------------------------------------------------ README checking

def competitor_patterns(config):
    pats = {}
    for domain, names in config["competitors"].items():
        parts = [re.escape(domain)] + [r"\b" + re.escape(n) + r"\b" for n in names]
        pats[domain] = re.compile("|".join(parts), re.IGNORECASE)
    return pats


def competitors_in(text, patterns):
    return sorted(d for d, p in patterns.items() if p.search(text))


def already_listed(text, config):
    low = text.lower()
    return any(m in low for m in config["product"]["already_listed_markers"])


def first_competitor_line(lines, patterns):
    for i, line in enumerate(lines):
        if any(p.search(line) for p in patterns.values()):
            return i
    return None


def section_for(lines, index):
    for line in reversed(lines[:index + 1]):
        m = HEADING.match(line)
        if m:
            return re.sub(r"[*_`]", "", m.group(2)).strip()
    return ""


def draft_line(template, product):
    """An Embody entry in the same shape as a competitor's entry."""
    stripped = template.strip()
    if stripped.startswith("|"):
        return "Table row: copy the columns of the competitor row"
    bullet = re.match(r"^(\s*(?:[-*+]|\d+\.)\s+)", template)
    prefix = bullet.group(1) if bullet else "- "
    link = LINK.search(template)
    bold = bool(link) and template[max(0, link.start() - 2):link.start()] == "**"
    entry = f"[{product['name']}]({product['url']})"
    if bold:
        entry = f"**{entry}**"
    sep = " - "
    if link:
        after = template[link.end():]
        after = after[after.find(")") + 1:] if ")" in after else after
        after = after.lstrip("*")
        m = re.match(r"^\s*([:–—-])\s*", after)
        if m:
            sep = ": " if m.group(1) == ":" else f" {m.group(1)} "
    return f"{prefix}{entry}{sep}{product['description']}"


def category_for(repo):
    name = repo["full_name"].lower()
    desc = (repo.get("description") or "").lower()
    if "mcp" in name and any(w in name + desc for w in ("registry", "servers", "directory")):
        return "MCP registries and plugin directories"
    if "awesome" in name or "awesome" in desc or "curated list" in desc:
        return "Repo (awesome list)"
    if any(w in name + desc for w in ("registry", "catalog", "directory", "list of")):
        return "Developer registries"
    return "Repo (project)"


def noise_reason(repo, config):
    """Repos that look like lists but take no pull requests, or are off topic."""
    name = repo["name"].lower()
    desc = (repo.get("description") or "").lower()
    ex = config["exclude"]
    if name in ex["personal_list_names"] or any(w in name or w in desc for w in ex["personal_list_words"]):
        return "personal starred-repos list"
    if any(w in name or w in desc for w in ex["off_topic_words"]):
        return "off topic"
    return None


def contributing_flags(gh, full_name, config):
    for path in CONTRIBUTING_PATHS:
        text = gh.file(full_name, path)
        if text:
            low = text.lower()
            return [f for f in config["contributing_red_flags"] if f in low]
    return []


def days_since(iso, now):
    then = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    return (now - then).days


def check_repo(gh, repo, config, patterns, now, lists_only=False):
    """Return (row, None) for a candidate or (None, reason) for a skip."""
    f = config["filters"]
    category = category_for(repo)
    if repo.get("archived"):
        return None, "archived"
    if repo.get("fork"):
        return None, "fork"
    if repo.get("stargazers_count", 0) < f["min_stars"]:
        return None, "too few stars"
    if days_since(repo["pushed_at"], now) > f["max_days_since_push"]:
        return None, "inactive"
    noise = noise_reason(repo, config)
    if noise:
        return None, noise
    if lists_only and category == "Repo (project)":
        return None, "project (--lists-only)"
    text = gh.readme(repo["full_name"])
    if not text:
        return None, "no README"
    if already_listed(text, config):
        return None, "already lists Embody"
    found = competitors_in(text, patterns)
    if len(found) < f["min_competitors"]:
        return None, "fewer competitors than the minimum"
    lines = text.splitlines()
    idx = first_competitor_line(lines, patterns)
    section = section_for(lines, idx) if idx is not None else ""
    if category == "Repo (project)":
        draft = "Project, not a list: Embody would need adding as a supported provider (code change)"
    else:
        draft = draft_line(lines[idx], config["product"]) if idx is not None else ""
    flags = contributing_flags(gh, repo["full_name"], config)
    notes = [f"{repo['stargazers_count']} stars", f"last push {repo['pushed_at'][:10]}"]
    if section:
        notes.append(f"Section: {section}")
    if flags:
        notes.append("CONTRIBUTING warns: " + ", ".join(flags))
    if draft:
        notes.append(f"Draft: {draft}")
    row = dict.fromkeys(SHEET_COLUMNS, "")
    row.update({
        "Status": "To review",
        "Domain/URL": repo["html_url"],
        "tierA": str(len(found)),
        "competitors": ", ".join(found),
        "Source": "github-embody-growth-scout",
        "Opportunity": repo["name"],
        "Category": category,
        "Notes": " | ".join(notes),
    })
    return row, None


def score(row):
    stars = int(re.match(r"(\d+)", row["Notes"]).group(1))
    warned = "CONTRIBUTING warns" in row["Notes"]
    project = row["Category"] == "Repo (project)"
    return (warned, project, -int(row["tierA"]), -stars)


def write_rows(path, rows):
    """Write sorted rows, replacing the file in one step so it is never half written."""
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=SHEET_COLUMNS)
        w.writeheader()
        w.writerows(sorted(rows, key=score))
    os.replace(tmp, path)


# ------------------------------------------------------------------------ main

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--sheet", required=True, help="CSV export of the outreach sheet")
    ap.add_argument("--out", default="candidates.csv")
    ap.add_argument("--config", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json"))
    ap.add_argument("--max-queries", type=int, default=0, help="stop after N searches (0 = all)")
    ap.add_argument("--query", action="append", help="run this search instead of the built-in ones (repeatable)")
    ap.add_argument("--lists-only", action="store_true", help="skip projects; keep lists and registries")
    ap.add_argument("--workers", type=int, default=6, help="repos checked at the same time")
    ap.add_argument("--max-repos", type=int, default=0, help="check at most N new repos (0 = all)")
    args = ap.parse_args(argv)

    with open(args.config, encoding="utf-8") as f:
        config = json.load(f)
    token = os.environ.get("GITHUB_TOKEN") or None
    if not token:
        log("GITHUB_TOKEN not set: running slowly, with GitHub's anonymous limits")
    gh = GitHub(token)
    patterns = competitor_patterns(config)
    known = known_repos(args.sheet)
    log(f"{len(known)} repos already in the sheet")

    queries = args.query or build_queries(config)
    if args.max_queries:
        queries = queries[:args.max_queries]
    found = {}
    for n, q in enumerate(queries, 1):
        items = gh.search_repos(q)
        new = 0
        for repo in items:
            key = normalise(repo["full_name"])
            if key not in known and key not in found:
                found[key] = repo
                new += 1
        log(f"[{n}/{len(queries)}] {q}: {len(items)} results, {new} new")

    repos = sorted(found.values(), key=lambda r: -r.get("stargazers_count", 0))
    if args.max_repos:
        repos = repos[:args.max_repos]
    now = datetime.now(timezone.utc)
    rows, skipped = [], {}
    try:
        with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
            jobs = [pool.submit(check_repo, gh, r, config, patterns, now, args.lists_only) for r in repos]
            for n, job in enumerate(as_completed(jobs), 1):
                row, reason = job.result()
                if row:
                    rows.append(row)
                else:
                    skipped[reason] = skipped.get(reason, 0) + 1
                if n % 50 == 0 or n == len(jobs):
                    log(f"checked {n}/{len(jobs)}, {len(rows)} candidates")
                    write_rows(args.out, rows)
    except BaseException:
        write_rows(args.out, rows)
        log(f"stopped early: {len(rows)} candidates found so far are saved in {args.out}")
        raise
    write_rows(args.out, rows)
    log(f"\n{len(repos)} new repos checked, {len(rows)} candidates written to {args.out}")
    for reason, count in sorted(skipped.items(), key=lambda kv: -kv[1]):
        log(f"  skipped {count}: {reason}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

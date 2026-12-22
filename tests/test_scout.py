import csv
import io
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import scout  # noqa: E402

with open(os.path.join(os.path.dirname(__file__), "..", "config.json"), encoding="utf-8") as f:
    CONFIG = json.load(f)
PATTERNS = scout.competitor_patterns(CONFIG)
NOW = datetime(2026, 12, 22, tzinfo=timezone.utc)

README = """# Awesome Agent Sandboxes

## Intro
Some text.

## Cloud sandboxes
- [E2B](https://e2b.dev) - Open-source cloud sandboxes for agents.
- [Daytona](https://daytona.io) - Secure infrastructure for AI code.

## Other
- [Modal](https://modal.com): serverless compute.
"""


class FakeGitHub:
    def __init__(self, readmes, files=None):
        self.readmes = readmes
        self.files = files or {}

    def readme(self, name):
        return self.readmes.get(name, "")

    def file(self, name, path):
        return self.files.get((name, path), "")


def repo(name="o/awesome-sandboxes", **kw):
    r = {"full_name": name, "name": name.split("/")[1], "html_url": f"https://github.com/{name}",
         "description": "A curated list", "stargazers_count": 120, "pushed_at": "2026-12-01T00:00:00Z",
         "archived": False, "fork": False}
    r.update(kw)
    return r


class SheetTests(unittest.TestCase):
    def test_known_repos_from_any_column(self):
        with tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False, newline="") as f:
            w = csv.writer(f)
            w.writerow(scout.SHEET_COLUMNS)
            w.writerow(["T", "Live", "", "", "https://github.com/Arjan/Awesome-X/pull/65", "",
                        "x.com", "", "", "", "", "", "", "", ""])
            w.writerow(["T", "", "", "", "", "", "https://github.com/a/b.git", "", "", "", "", "", "", "",
                        "Repo: github.com/c/d."])
        try:
            self.assertEqual(scout.known_repos(f.name), {"arjan/awesome-x", "a/b", "c/d"})
        finally:
            os.unlink(f.name)


class QueryTests(unittest.TestCase):
    def test_pairs_and_list_words(self):
        qs = scout.build_queries(CONFIG)
        n = len(CONFIG["search_terms"])
        self.assertEqual(len(qs), n * (n - 1) // 2 + n * len(CONFIG["list_topics"]))
        self.assertIn("e2b daytona in:readme", qs)
        self.assertIn("e2b in:readme topic:awesome-list", qs)
        self.assertEqual(len(set(qs)), len(qs))


class ReadmeTests(unittest.TestCase):
    def test_competitors_by_domain_and_name(self):
        self.assertEqual(scout.competitors_in(README, PATTERNS), ["daytona.io", "e2b.dev", "modal.com"])

    def test_name_needs_word_boundary(self):
        self.assertEqual(scout.competitors_in("use e2bx and koyebcloud", PATTERNS), [])

    def test_already_listed(self):
        self.assertTrue(scout.already_listed("see https://www.TestMuAI.com/embody/", CONFIG))
        self.assertTrue(scout.already_listed("[x](https://github.com/LambdaTest/embody)", CONFIG))
        self.assertFalse(scout.already_listed(README, CONFIG))

    def test_section_is_heading_above_first_competitor(self):
        lines = README.splitlines()
        i = scout.first_competitor_line(lines, PATTERNS)
        self.assertIn("E2B", lines[i])
        self.assertEqual(scout.section_for(lines, i), "Cloud sandboxes")

    def test_draft_copies_bullet_and_separator(self):
        p = CONFIG["product"]
        self.assertEqual(scout.draft_line("- [E2B](https://e2b.dev) - Sandboxes.", p),
                         f"- [TestMu Embody]({p['url']}) - {p['description']}")
        self.assertEqual(scout.draft_line("* **[E2B](https://e2b.dev)**: Sandboxes.", p),
                         f"* **[TestMu Embody]({p['url']})**: {p['description']}")
        self.assertEqual(scout.draft_line("| [E2B](https://e2b.dev) | yes |", p),
                         "Table row: copy the columns of the competitor row")

    def test_category(self):
        self.assertEqual(scout.category_for(repo("o/awesome-x")), "Repo (awesome list)")
        self.assertEqual(scout.category_for(repo("o/mcp-registry", description="")),
                         "MCP registries and plugin directories")
        self.assertEqual(scout.category_for(repo("o/agent-kit", description="SDK")), "Repo (project)")


class CheckRepoTests(unittest.TestCase):
    def check(self, r, readme=README, files=None):
        return scout.check_repo(FakeGitHub({r["full_name"]: readme}, files), r, CONFIG, PATTERNS, NOW)

    def test_candidate_row(self):
        row, reason = self.check(repo())
        self.assertIsNone(reason)
        self.assertEqual(list(row), scout.SHEET_COLUMNS)
        self.assertEqual(row["Status"], "To review")
        self.assertEqual(row["tierA"], "3")
        self.assertIn("Section: Cloud sandboxes", row["Notes"])
        self.assertIn("Draft: - [TestMu Embody]", row["Notes"])

    def test_skips(self):
        self.assertEqual(self.check(repo(archived=True))[1], "archived")
        self.assertEqual(self.check(repo(fork=True))[1], "fork")
        self.assertEqual(self.check(repo(stargazers_count=3))[1], "too few stars")
        self.assertEqual(self.check(repo(pushed_at="2025-01-01T00:00:00Z"))[1], "inactive")
        self.assertEqual(self.check(repo(), readme="")[1], "no README")
        self.assertEqual(self.check(repo(), readme=README + "\n- TestMu Embody")[1], "already lists Embody")
        self.assertEqual(self.check(repo(), readme="only e2b here")[1], "fewer competitors than the minimum")

    def test_contributing_warning(self):
        r = repo()
        row, _ = self.check(r, files={(r["full_name"], "CONTRIBUTING.md"): "Open source only, please."})
        self.assertIn("CONTRIBUTING warns: open source only", row["Notes"])

    def test_score_puts_warned_last(self):
        lst = "Repo (awesome list)"
        a = {"tierA": "2", "Notes": "50 stars", "Category": lst}
        b = {"tierA": "5", "Notes": "10 stars | CONTRIBUTING warns: x", "Category": lst}
        c = {"tierA": "2", "Notes": "900 stars", "Category": lst}
        d = {"tierA": "6", "Notes": "9000 stars", "Category": "Repo (project)"}
        self.assertEqual(sorted([a, b, c, d], key=scout.score), [c, a, d, b])

    def test_project_gets_no_list_line(self):
        row, _ = self.check(repo("o/agent-kit", description="SDK"))
        self.assertIn("Project, not a list", row["Notes"])
        self.assertNotIn("[TestMu Embody]", row["Notes"])


class NoiseTests(unittest.TestCase):
    def check(self, r, **kw):
        return scout.check_repo(FakeGitHub({r["full_name"]: README}), r, CONFIG, PATTERNS, NOW, **kw)

    def test_personal_star_lists(self):
        self.assertEqual(self.check(repo("u/awesome"))[1], "personal starred-repos list")
        self.assertEqual(self.check(repo("u/awesome-stars"))[1], "personal starred-repos list")
        self.assertEqual(self.check(repo("u/x", description="My starred repos"))[1], "personal starred-repos list")

    def test_off_topic(self):
        self.assertEqual(self.check(repo("u/awesome-ai-startups-hiring"))[1], "off topic")
        self.assertEqual(self.check(repo("u/awesome-ai-agent-attacks"))[1], "off topic")

    def test_real_lists_kept(self):
        for name in ("u/awesome-ai-sandboxes", "u/free-for-dev", "u/awesome-mcp-servers"):
            self.assertIsNone(self.check(repo(name))[1], name)

    def test_lists_only(self):
        proj = repo("o/agent-kit", description="SDK")
        self.assertEqual(self.check(proj, lists_only=True)[1], "project (--lists-only)")
        self.assertIsNone(self.check(proj)[1])
        self.assertIsNone(self.check(repo(), lists_only=True)[1])


class WriteRowsTests(unittest.TestCase):
    def test_sorted_and_complete(self):
        lst = "Repo (awesome list)"
        rows = [dict.fromkeys(scout.SHEET_COLUMNS, "") for _ in range(2)]
        rows[0].update({"tierA": "2", "Notes": "5 stars", "Category": lst, "Opportunity": "low"})
        rows[1].update({"tierA": "9", "Notes": "5 stars", "Category": lst, "Opportunity": "high"})
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "c.csv")
            scout.write_rows(path, rows)
            got = list(csv.DictReader(open(path, encoding="utf-8")))
            self.assertEqual([r["Opportunity"] for r in got], ["high", "low"])
            self.assertEqual(os.listdir(d), ["c.csv"])


class MainTests(unittest.TestCase):
    def test_partial_results_saved_when_stopped(self):
        good, bad = repo("o/awesome-a"), repo("o/awesome-b")

        class Boom(FakeGitHub):
            def readme(self, name):
                if name == bad["full_name"]:
                    raise RuntimeError("rate limit resets in 3000s")
                return README

        class FakeAPI(Boom):
            def __init__(self, token=None):
                super().__init__({})

            def search_repos(self, q):
                return [good, bad]

        with tempfile.TemporaryDirectory() as d:
            sheet = os.path.join(d, "s.csv")
            out = os.path.join(d, "c.csv")
            with open(sheet, "w", encoding="utf-8") as f:
                f.write(",".join(scout.SHEET_COLUMNS) + "\n")
            orig = scout.GitHub
            scout.GitHub = FakeAPI
            try:
                with self.assertRaises(RuntimeError):
                    scout.main(["--sheet", sheet, "--out", out, "--query", "x", "--workers", "1"])
            finally:
                scout.GitHub = orig
            got = list(csv.DictReader(open(out, encoding="utf-8")))
            self.assertEqual([r["Opportunity"] for r in got], ["awesome-a"])


class RateLimitTests(unittest.TestCase):
    def test_404_is_none(self):
        import urllib.error

        def opener(req, timeout):
            raise urllib.error.HTTPError(req.full_url, 404, "nf", {}, io.BytesIO())
        self.assertIsNone(scout.GitHub(opener=opener)._get("/x"))

    def test_token_header_sent(self):
        seen = {}

        class Resp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def opener(req, timeout):
            seen.update(req.headers)
            return Resp(b"ok")
        scout.GitHub("t0k", opener=opener)._get("/x")
        self.assertEqual(seen["Authorization"], "Bearer t0k")


if __name__ == "__main__":
    unittest.main()

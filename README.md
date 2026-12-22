# github-embody-growth-scout

Finds GitHub repos where TestMu Embody could be listed: awesome lists, MCP
registries and tool catalogs that already list Embody's competitors (E2B,
Daytona, Browserbase, Modal and others) but not Embody. New finds are added to
the "Embody - Backlinks Outreach" sheet.

## Plan

| Step | What | State |
|---|---|---|
| 1 | Search GitHub, skip repos already in the sheet, score the rest, write `candidates.csv` | Built |
| 2 | Add approved candidates to the sheet | Not started |
| 3 | Post each candidate to Slack with the planned change; approve or reject | Not started |
| 4 | On approval: fork, add the Embody line, open the pull request, write the link back | Not started |

Step 1 posts nothing and opens no pull requests.

## Run step 1

1. Export the sheet's "Outreach List" tab as CSV to `data/outreach.csv`.
2. Set a GitHub token. A fine-grained token with no repository permissions is
   enough, because it only reads public repos:

   ```
   export GITHUB_TOKEN=...
   ```

   Without a token the script still runs, but GitHub allows only 10 searches a
   minute and 60 other calls an hour.
3. Run it:

   ```
   python3 scout.py --sheet data/outreach.csv --out data/candidates.csv
   ```

Options:

- `--lists-only`: skip projects and keep only lists and registries
- `--workers N`: how many repos to check at the same time (default 6)
- `--max-queries N`: stop after N searches
- `--max-repos N`: check at most N new repos
- `--query "..."`: run your own GitHub search instead of the built-in ones (repeatable)

Python 3.9 or later, standard library only.

## How it decides

**Searches** (from `config.json`):
- every pair of competitor names in one README, for example `e2b daytona in:readme`
- each competitor name in repos tagged with a list topic, for example
  `e2b in:readme topic:awesome-list`

**Skips** a repo when:
- it is already anywhere in the sheet
- it is archived or a fork
- it is a personal "my starred repos" list, which takes no pull requests
- it is off topic, for example a jobs or security-incident list
- it has fewer than 10 stars
- nothing was pushed in 180 days
- its README already mentions Embody
- its README mentions fewer than 2 competitors

**Writes** one row per candidate in the sheet's column order, with:
- Status `To review` and Source `github-embody-growth-scout`
- `tierA`: how many competitors the README lists, as in the sheet
- `Category`: `Repo (awesome list)`, `MCP registries and plugin directories`,
  `Developer registries` or `Repo (project)`
- `Notes`: stars, last push, the README section where the first competitor
  appears, any warning from CONTRIBUTING.md (for example "open source only"),
  and a draft Embody line in the same format as the competitor's line

**Order:**
1. lists before projects. A project, for example an agent framework that
   supports several sandboxes, would need Embody added in code, so it gets no
   draft line.
2. more competitors first
3. more stars first

Rows with a CONTRIBUTING warning go last.

**Saving:** the output file is rewritten every 50 repos. If a run stops early,
for example because the GitHub rate limit resets too far away, the candidates
found so far are kept.

## Tests

```
python3 -m unittest discover -s tests
```

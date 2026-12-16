# unf4year

An open-source 4-year degree planner for University of North Florida (UNF) students. It is meant to be friendlier than the planner built into myWings (Degree Works).

> **Planning tool, not official advising.** Course offerings, prerequisites and degree requirements are collected from public UNF pages and can be wrong or out of date. Always verify your plan with your academic advisor and myWings.

## Planned features
- Your whole 4 years on one screen, with the offering season (fall-only, spring-only) shown on every course
- Prerequisite checks against the terms before each course
- A plain-English requirements checklist
- Professor ratings from RateMyProfessors
- What-if comparisons for majors and minors
- No login: the plan lives in your browser, a share link, JSON, or a readable PDF that can be re-imported
- Transcript import, parsed entirely in your browser (the file never leaves your device)

## Data sources
- UNF catalog course API (`webappsapi.unf.edu`)
- UNF Banner 9 public class search (`banregister.unf.edu`), for section history and prerequisites
- UNF catalog program pages (`unf.edu/catalog/programs`), for degree requirements
- RateMyProfessors, through its unofficial GraphQL API

## Layout
- `web/`: Next.js (App Router, TypeScript, Tailwind, shadcn/ui) frontend
- `scrapers/`: Python package `unf_scrapers` that writes static JSON to `web/public/data/` once per term
- No backend and no database.

## Local setup
```bash
# web
cd web && npm ci && npm run dev

# scrapers
cd scrapers && python -m venv .venv && . .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e ".[dev]" && pytest
```

## Building the dataset
```bash
cd scrapers && python -m unf_scrapers.build_dataset
```
Runs the catalog, Banner, prerequisite, program and RateMyProfessors steps in memory, validates the result against the data contract, then writes `courses.json`, `offerings.json`, `prereqs.json`, `programs.json`, `professors.json` and `meta.json` to `web/public/data/` and prints a summary. It takes a while on a cold cache (RMP is paced at one request per 2 seconds); responses are cached in `scrapers/.cache`.

| Flag | Meaning |
| --- | --- |
| `--out DIR` | Output directory (default `web/public/data`; the `sample` folder is refused) |
| `--catalog-year YYYY-YYYY` | Catalog year (default `2026-2027`) |
| `--terms N` | Number of recent Banner terms (default 12) |
| `--skip-rmp` | Keep the existing `professors.json` and make no RMP requests |
| `--offline` | Use only cached responses; a cache miss is a fatal error |
| `--cache-dir DIR` | Response cache (default `scrapers/.cache`) |
| `--force` | With an existing dataset, write anyway despite a count below 80% of the previous `meta.json`, failed programs or RMP lookups, or an unreadable `meta.json` |

Exit codes: `0` written; `1` fatal stage error, contract violation or sharp shrink (nothing written; with an existing dataset this includes failed programs or RMP lookups and an unreadable `meta.json`, unless `--force`); `2` usage error; `3` written, but some program pages or RMP lookups failed (first run or `--force`) (listed in the summary and `meta.json`). Check an existing directory with `python -m unf_scrapers.dataset_contract --dir DIR [--sample]`.

## Contributing
Work is tracked in [GitHub issues](https://github.com/ismaelromeroo/unf4year/issues). Use one branch per issue (`issue-<n>-<slug>`) and open one PR per issue. Issues labelled `ui-owner` are built by the repo owner.

## Credits
- [AntAlmanac](https://github.com/icssc/AntAlmanac) (MIT): UI and schedule-builder patterns are adapted with attribution.
- [uci4yearplan](https://github.com/calebvergene/uci4yearplan): inspiration only. It has no license, so no code is used.

## License
[MIT](LICENSE)

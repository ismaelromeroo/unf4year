# unf4year agent rules

- Work one GitHub issue at a time on branch `issue-<n>-<slug>`; open a PR when done. Never commit to `main`.
- **Never edit `web/app/` or `web/components/`, and never pick up `ui-owner` issues.** The owner builds all UI.
- Python (`scrapers/`): snake_case, type hints on every signature, a docstring on every public function.
- TypeScript (`web/lib/`): camelCase functions, PascalCase components/classes. Small single-purpose modules.
- Reuse existing helpers (e.g. `course_code.normalize`) instead of duplicating; no dead code.
- Generated data lives in `web/public/data/`; scraper cache is `scrapers/.cache/` (gitignored).
- Checks: `npm run lint && npm run build && npm test` in `web/`, `pytest` in `scrapers/`.

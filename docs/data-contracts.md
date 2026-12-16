# Data contracts

Types live in `web/lib/types.ts`; loaders in `web/lib/data.ts`. This page documents the JSON files.

The loaders are browser-only unless a `read` function is passed in `LoadOptions`: the default reader uses a relative `fetch` and throws on the server. `loadMeta` (and so `loadDataset`) throws when `meta.schemaVersion` is not `1`.

## Overview

- Location: `web/public/data/*.json` (real data) and `web/public/data/sample/*.json` (hand-made fixtures).
- Sample switch: set `NEXT_PUBLIC_DATA_SOURCE` to `real` or `sample`. Unset means `sample`; any other value throws.
- Course codes are always `"SUB 1234"` or `"SUB 1234L"`: three capital letters, one space, four digits, optional letter.
- Term codes are `YYYY10` (spring), `YYYY50` (summer), `YYYY80` (fall), e.g. `202580` is fall 2025.
- `meta.json` carries `schemaVersion` (currently `1`).
- `Plan`, `Semester` and `CompletedCourse` are browser-only (local storage); no file is produced for them.
- Changing a contract: update `types.ts`, this document and the sample fixtures in one PR, and bump `schemaVersion`.

## courses.json

Producer: catalog scraper (#3). Consumers: course search, planner, validators. Shape: object keyed by course code (`CoursesFile`).
Missing key: the course is not in the catalog.

| Field | Type | Notes |
| --- | --- | --- |
| `code` | string | Equals the key and `${subject} ${number}` |
| `subject`, `number` | string | e.g. `"MAA"`, `"4211"` |
| `title` | string | General-education prefix removed |
| `credits` | number | Minimum credits |
| `creditsMax` | number, optional | Only for variable-credit courses; set only when max > min |
| `description` | string | Plain text; `Prerequisite:` / `Co-requisite:` lines kept |
| `department`, `college` | string | Catalog names |
| `level` | `"undergraduate"` \| `"graduate"` | |
| `attributes` | string[] | General-education tags such as `"GM"`, `"GW"` |

Catalog-field mapping:

- `creditHours` `"v. 1-3"` becomes `credits: 1`, `creditsMax: 3`; `"3"` becomes `credits: 3`.
- Leading general-education prefixes matching `^((?:\([A-Z]{1,3}\)\s*)+)(?:[-–:]\s*)?` are stripped from the title. Stacked prefixes such as `(GM)(GW)` are all removed, `-`, `–` or `:` is accepted as a separator, and each code goes into `attributes`, de-duplicated in order.
- `description` is HTML converted to plain text.

```json
"STA 4906": { "code": "STA 4906", "subject": "STA", "number": "4906", "title": "Directed Individual Studies",
  "credits": 1, "creditsMax": 3, "description": "...", "department": "Mathematics & Statistics",
  "college": "College of Arts and Sciences", "level": "undergraduate", "attributes": [] }
```

## offerings.json

Producer: schedule scraper. Consumers: planner (term availability), recommendations. Keyed by course code.
Missing key: not offered in any term of `meta.termsCovered`.

| Field | Type | Notes |
| --- | --- | --- |
| `terms` | TermCode[] | Ascending; terms with at least one section |
| `seasons` | `{fall, spring, summer}` | Number of terms per season |
| `instructorsByTerm` | Record<TermCode, string[]> | Banner display names |
| `avgFillRate` | number \| null | 0 to 1 |

```json
"MAA 4211": { "terms": ["202480", "202580"], "seasons": { "fall": 2, "spring": 0, "summer": 0 },
  "instructorsByTerm": { "202480": ["Example, Ada L."], "202580": ["Example, Ada L."] }, "avgFillRate": 0.8 }
```

## prereqs.json

Producer: prerequisite parser. Consumers: planner validation. Keyed by course code.
Missing key: no prerequisites. Trees may reference codes absent from `courses.json` in real data; the sample fixture is stricter and a test requires every referenced code to exist.

`PrereqNode` is one of `{and: PrereqNode[]}`, `{or: PrereqNode[]}`, `{course, minGrade?, coreq?}` (`coreq` true means may be taken concurrently), or `{raw: string}` for text the parser could not interpret.

```json
"STA 4321": { "or": [{ "course": "MAC 2312" }, { "raw": "approval of the department" }] }
```

## programs.json

Producer: program scraper. Consumers: degree audit, planner. Shape: array (`ProgramsFile`).

| Field | Type | Notes |
| --- | --- | --- |
| `id` | string | Unique, e.g. `"COAS-BSASTA"` |
| `name`, `url` | string | |
| `type` | `"major"` \| `"minor"` | |
| `notes` | string[] | e.g. `"A minor is required."` |
| `sections` | RequirementSection[] | `{name, credits: number \| null, rules}` |

Rules: `{type: "all", courses}` requires every course; `{type: "select", count, courses, label}` requires `count` courses from the list (`count` counts courses, not credits).

```json
{ "type": "select", "count": 2, "courses": ["STA 4202", "STA 4222", "STA 4502"], "label": "Choose two statistics electives" }
```

## professors.json

Producer: RateMyProfessors scraper (GraphQL). Consumers: instructor ratings in the planner. Keyed by Banner display name `"Last, First M."`.
Missing key: no confident RMP match; the name appears in `meta.parseReport.unmatchedProfessors` or `ambiguousProfessors`.
RMP's `-1` for `wouldTakeAgainPercent` becomes `null`; `avgRating`, `avgDifficulty` and `wouldTakeAgainPercent` are `null` when `numRatings` is 0; values are rounded to 1 decimal.

| Field | Type |
| --- | --- |
| `rmpId` | string |
| `legacyId` | number |
| `firstName`, `lastName`, `department` | string |
| `avgRating`, `avgDifficulty`, `wouldTakeAgainPercent` | number \| null |
| `numRatings` | number (0 means no ratings) |

## meta.json

Producer: `python -m unf_scrapers.build_dataset` (see the README for flags and exit codes), which writes all six files in one run after validating them with `unf_scrapers.dataset_contract`. Consumers: app shell, validators.

| Field | Type | Notes |
| --- | --- | --- |
| `schemaVersion` | `1` | |
| `sample` | boolean | True for fixtures |
| `builtAt` | string | ISO 8601 |
| `catalogYear` | string | e.g. `"2026-2027"` |
| `termsCovered` | TermCode[] | Terms the offerings data spans |
| `counts` | object | Entry counts of the five other files |
| `parseReport` | object | `prereqsParsed`, `prereqsRaw`, `prereqParseRate`, `unmatchedProfessors`, `ambiguousProfessors`, `failedPrograms: {url, reason}[]` |

The build writes the files one by one with `meta.json` last, so a finished `meta.json` means the run completed. The final renames are not atomic as a group: a crash mid-way can leave a mix of new and old files, and the next run fixes it. The validator also requires integer `credits`, `select.count` between 1 and the number of courses, string `minGrade`, and `instructorsByTerm` keys that are in `terms`. The build refuses to write when a count falls below 80% of the previous `meta.json` unless `--force` is given, and likewise when some program pages or RMP lookups failed and a previous dataset exists.

Parse report definitions: `prereqsRaw` is the number of prereq trees containing at least one `{raw}` node; `prereqsParsed` is the number of trees with none; `prereqParseRate` is `prereqsParsed` divided by the total number of trees.

## Plan exports

Browser-only formats written by `web/lib/planCodec.ts` and `web/lib/planPdf.ts`; nothing here is written to `public/data`. The format version is `PLAN_STORAGE_VERSION` from `planStore.ts`.

- **Share URL:** `<origin>/plan#plan=<version>.<payload>`. The payload is `lz-string` `compressToEncodedURIComponent(JSON.stringify(plan))`. The version sits outside the compressed part so it can be checked first.
- **JSON file:** `{ "format": "unf4year-plan", "version": 1, "exportedAt": ISO 8601, "catalogYear"?: string, "plan": Plan }`. `catalogYear` is informational only.
- **PDF:** the JSON file is attached as `unf4year-plan.json`; the `#plan=...` fragment is also stored in the Info key `UNF4YearPlan`. The share URL is printed on the page as a last resort.
- **Limits (all paths):** hash at most 14,000 characters (a maximum-size plan is about 11,000), JSON at most 256 KB, at most 40 semesters, 15 courses per semester, 300 completed courses and 10 programs, strings at most 64 characters, course codes `AAA 1234` with an optional trailing letter.
- **Errors:** importers return `{ ok: false, error: { reason, message } }` and never throw; `message` is ready to show to the user.

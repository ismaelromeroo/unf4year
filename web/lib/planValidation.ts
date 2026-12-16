import type {
  CourseCode,
  Dataset,
  Offering,
  Plan,
  PrereqNode,
  Season,
  TermCode,
} from "./types";

/** The parts of a plan that validation reads. */
export type ValidationPlan = Pick<Plan, "semesters" | "completed">;
/** The parts of the dataset that validation reads. */
export type ValidationData = Pick<Dataset, "prereqs" | "offerings">;

/** Average fill rate at or above which a course is flagged as filling up. */
export const FILLS_UP_THRESHOLD = 0.9;

/** One problem found on a planned course. */
export type Warning =
  | { kind: "missingPrereq"; unmet: PrereqNode }
  | { kind: "rawPrereq"; text: string[] }
  | { kind: "offSeason"; season: Season; offeredSeasons: Season[] }
  | { kind: "fillsUp"; avgFillRate: number };

/** Discriminant of {@link Warning}. */
export type WarningKind = Warning["kind"];
/** Warnings keyed by semester id, then by course code ([] when clean). */
export type PlanWarnings = Record<TermCode, Record<CourseCode, Warning[]>>;

type Verdict = "met" | "unmet" | "unknown";

/** What the student is considered to have taken when a course is evaluated. */
interface TakenContext {
  /** Completed course code to its recorded grades. */
  completed: Map<CourseCode, (string | null)[]>;
  /** Courses planned in strictly earlier semesters. */
  earlier: Set<CourseCode>;
  /** Courses planned in the same semester. */
  sameTerm: Set<CourseCode>;
}

/** Passing letter grades, best first. */
const GRADE_SCALE = ["A", "A-", "B+", "B", "B-", "C+", "C", "C-", "D+", "D", "D-"];
/** Grades that never satisfy a prerequisite, whatever the minimum. */
const FAILING_GRADES = new Set(["F", "W", "WF", "I", "NG", "U"]);
const LOWEST_PASSING_GRADE = "D-";
const SEASON_BY_SUFFIX: Record<string, Season> = {
  "10": "spring",
  "50": "summer",
  "80": "fall",
};
const SEASONS: Season[] = ["fall", "spring", "summer"];

function seasonOf(term: TermCode): Season | null {
  const match = /^\d{4}(10|50|80)$/.exec(term);
  return match ? SEASON_BY_SUFFIX[match[1]] : null;
}

/**
 * True when a recorded grade satisfies the optional minimum grade.
 * A null grade (in progress or unrecorded) passes. Failing grades never pass.
 * A grade outside the scale (S, P, transfer codes) passes even with a minimum.
 * An unrecognised minimum falls back to the plain "is a passing grade" check.
 */
function gradeMeets(grade: string | null, minGrade?: string): boolean {
  if (grade === null) return true;
  if (FAILING_GRADES.has(grade)) return false;
  const gradeRank = GRADE_SCALE.indexOf(grade);
  if (gradeRank === -1) return true;
  const minRank = GRADE_SCALE.indexOf(minGrade ?? LOWEST_PASSING_GRADE);
  if (minRank === -1) return true;
  return gradeRank <= minRank;
}

function evaluate(node: PrereqNode, taken: TakenContext): Verdict {
  if ("raw" in node) return "unknown";
  if ("course" in node) {
    const grades = taken.completed.get(node.course);
    const met =
      (grades?.some((grade) => gradeMeets(grade, node.minGrade)) ?? false) ||
      taken.earlier.has(node.course) ||
      (node.coreq === true && taken.sameTerm.has(node.course));
    return met ? "met" : "unmet";
  }
  const isAnd = "and" in node;
  const verdicts = (isAnd ? node.and : node.or).map((child) => evaluate(child, taken));
  const decisive: Verdict = isAnd ? "unmet" : "met";
  if (verdicts.includes(decisive)) return decisive;
  return verdicts.includes("unknown") ? "unknown" : isAnd ? "met" : "unmet";
}

/**
 * Narrows a tree to the parts the student still has to satisfy: an `and` keeps
 * only children whose verdict is in `keep`; an unsatisfied `or` keeps all of them.
 */
function prune(node: PrereqNode, taken: TakenContext, keep: Verdict[]): PrereqNode {
  if ("and" in node) {
    const remaining = node.and.filter((child) => keep.includes(evaluate(child, taken)));
    return collapse(remaining.map((child) => prune(child, taken, keep)), "and");
  }
  if ("or" in node) {
    return collapse(node.or.map((child) => prune(child, taken, keep)), "or");
  }
  return node;
}

function collapse(children: PrereqNode[], op: "and" | "or"): PrereqNode {
  if (children.length === 1) return children[0];
  return op === "and" ? { and: children } : { or: children };
}

function collectRawText(node: PrereqNode): string[] {
  if ("raw" in node) return [node.raw];
  if ("and" in node) return node.and.flatMap(collectRawText);
  if ("or" in node) return node.or.flatMap(collectRawText);
  return [];
}

function prereqWarnings(tree: PrereqNode | undefined, taken: TakenContext): Warning[] {
  if (tree === undefined) return [];
  const verdict = evaluate(tree, taken);
  if (verdict === "met") return [];
  const warnings: Warning[] = [];
  if (verdict === "unmet") {
    warnings.push({ kind: "missingPrereq", unmet: prune(tree, taken, ["unmet"]) });
  }
  const text = collectRawText(prune(tree, taken, ["unmet", "unknown"]));
  if (text.length > 0) warnings.push({ kind: "rawPrereq", text });
  return warnings;
}

function seasonWarnings(
  term: TermCode,
  offering: Offering | undefined,
): Warning[] {
  const season = seasonOf(term);
  if (season === null) return [];
  const offeredSeasons = SEASONS.filter((candidate) => (offering?.seasons[candidate] ?? 0) > 0);
  return offeredSeasons.includes(season) ? [] : [{ kind: "offSeason", season, offeredSeasons }];
}

function fillWarnings(offering: Offering | undefined): Warning[] {
  const rate = offering?.avgFillRate ?? null;
  return rate !== null && rate >= FILLS_UP_THRESHOLD ? [{ kind: "fillsUp", avgFillRate: rate }] : [];
}

function indexCompleted(plan: ValidationPlan): Map<CourseCode, (string | null)[]> {
  const completed = new Map<CourseCode, (string | null)[]>();
  for (const { code, grade } of plan.completed) {
    completed.set(code, [...(completed.get(code) ?? []), grade]);
  }
  return completed;
}

/**
 * Computes per-course warnings for every planned semester, ordered by term code.
 * Pure: never mutates the plan or data.
 */
export function validatePlan(plan: ValidationPlan, data: ValidationData): PlanWarnings {
  const completed = indexCompleted(plan);
  const ordered = [...plan.semesters].sort((a, b) => (a.id < b.id ? -1 : a.id > b.id ? 1 : 0));
  const result: PlanWarnings = {};
  const earlier = new Set<CourseCode>();
  for (const semester of ordered) {
    const sameTerm = new Set(semester.courses);
    const taken: TakenContext = { completed, earlier, sameTerm };
    const byCourse: Record<CourseCode, Warning[]> = {};
    for (const code of semester.courses) {
      byCourse[code] = [
        ...prereqWarnings(data.prereqs[code], taken),
        ...seasonWarnings(semester.id, data.offerings[code]),
        ...fillWarnings(data.offerings[code]),
      ];
    }
    result[semester.id] = byCourse;
    sameTerm.forEach((code) => earlier.add(code));
  }
  return result;
}

import type {
  CourseCode,
  CoursesFile,
  Plan,
  Program,
  RequirementRule,
  RequirementSection,
} from "./types";

/** The part of a Plan that decides which courses count: completed and scheduled courses. */
export type PlanCourses = Pick<Plan, "completed" | "semesters">;

export type CourseStatus = "done" | "planned";
export type RuleStatus = CourseStatus | "missing";

export interface RuleProgress {
  label: string;
  status: RuleStatus;
  /** Courses counted toward this rule, in the rule's course order. */
  satisfiedBy: CourseCode[];
  /** Courses that could still fill the rule; empty unless the rule is missing. */
  options: CourseCode[];
}

export interface SectionProgress {
  name: string;
  creditsDone: number;
  creditsPlanned: number;
  creditsNeeded: number;
  rules: RuleProgress[];
}

/** Maps each course in the plan to done (completed, any grade) or planned (in a semester); done wins. */
export function courseStatuses(plan: PlanCourses): Map<CourseCode, CourseStatus> {
  const statuses = new Map<CourseCode, CourseStatus>();
  for (const semester of plan.semesters) {
    for (const code of semester.courses) statuses.set(code, "planned");
  }
  for (const { code } of plan.completed) statuses.set(code, "done");
  return statuses;
}

const unique = (codes: CourseCode[]): CourseCode[] => [...new Set(codes)];
const subjectOf = (code: CourseCode): string => code.split(" ")[0];
const plural = (count: number): string => (count === 1 ? "course" : "courses");

/** "MAC courses" when all codes share a subject, else "courses"; singular when count is 1. */
function courseNoun(codes: CourseCode[], count: number): string {
  const subjects = new Set(codes.map(subjectOf));
  const noun = plural(count);
  return subjects.size === 1 ? `${[...subjects][0]} ${noun}` : noun;
}

function allLabel(codes: CourseCode[]): string {
  if (codes.length === 0) return "No courses required";
  if (codes.length === 1) return `Take ${codes[0]}`;
  return `Take all ${codes.length} ${courseNoun(codes, codes.length)}`;
}

/** Plain-English label for a rule, e.g. "Pick 1 STA course from these 6". */
export function ruleLabel(rule: RequirementRule): string {
  const codes = unique(rule.courses);
  if (rule.type === "select" && rule.count <= 0) return allLabel([]);
  if (rule.type === "all" || rule.count >= codes.length) return allLabel(codes);
  return `Pick ${rule.count} ${courseNoun(codes, rule.count)} from these ${codes.length}`;
}

const creditsOf = (code: CourseCode, courses: CoursesFile): number => courses[code]?.credits ?? 0;

/** How many courses a rule needs: every listed course for `all`, else `count` capped at the options. */
function neededCount(rule: RequirementRule): number {
  const options = unique(rule.courses).length;
  return rule.type === "all" ? options : Math.max(0, Math.min(rule.count, options));
}

/** Credits a rule needs: all of them for `all`, the cheapest `count` options for `select`. */
function ruleCredits(rule: RequirementRule, courses: CoursesFile): number {
  const credits = unique(rule.courses)
    .map((code) => creditsOf(code, courses))
    .sort((a, b) => a - b);
  return credits.slice(0, neededCount(rule)).reduce((sum, c) => sum + c, 0);
}

/**
 * Greedy heuristic, not an optimal matching: it is deterministic but can miss a
 * better overall assignment. A course fills at most one rule per program.
 * `all` rules claim their courses first; `select` rules then pick candidates that
 * fewer later select rules could use, preferring done over planned, then rule order.
 * Returns the assigned courses (in rule order) for each rule, keyed by rule object.
 */
function assignCourses(
  program: Program,
  statuses: Map<CourseCode, CourseStatus>,
): Map<RequirementRule, CourseCode[]> {
  const rules = program.sections.flatMap((section) => section.rules);
  const assigned = new Map<RequirementRule, CourseCode[]>();
  const used = new Set<CourseCode>();
  const claim = (rule: RequirementRule, codes: CourseCode[]) => {
    for (const code of codes) used.add(code);
    assigned.set(rule, codes);
  };

  for (const rule of rules) {
    if (rule.type !== "all") continue;
    claim(rule, unique(rule.courses).filter((code) => statuses.has(code) && !used.has(code)));
  }

  const selects = rules.filter((rule) => rule.type === "select");
  selects.forEach((rule, index) => {
    const laterSelects = selects.slice(index + 1);
    const options = unique(rule.courses);
    const laterUses = (code: CourseCode) =>
      laterSelects.filter((later) => later.courses.includes(code)).length;
    const candidates = options
      .filter((code) => statuses.has(code) && !used.has(code))
      .sort(
        (a, b) =>
          laterUses(a) - laterUses(b) ||
          Number(statuses.get(b) === "done") - Number(statuses.get(a) === "done") ||
          options.indexOf(a) - options.indexOf(b),
      )
      .slice(0, neededCount(rule));
    claim(rule, options.filter((code) => candidates.includes(code)));
  });
  return assigned;
}

function ruleStatus(
  needed: number,
  satisfiedBy: CourseCode[],
  statuses: Map<CourseCode, CourseStatus>,
): RuleStatus {
  if (satisfiedBy.length < needed) return "missing";
  return satisfiedBy.every((code) => statuses.get(code) === "done") ? "done" : "planned";
}

function sectionProgress(
  section: RequirementSection,
  assigned: Map<RequirementRule, CourseCode[]>,
  statuses: Map<CourseCode, CourseStatus>,
  courses: CoursesFile,
): SectionProgress {
  let creditsDone = 0;
  let creditsPlanned = 0;
  const rules = section.rules.map((rule): RuleProgress => {
    const satisfiedBy = assigned.get(rule) ?? [];
    for (const code of satisfiedBy) {
      if (statuses.get(code) === "done") creditsDone += creditsOf(code, courses);
      else creditsPlanned += creditsOf(code, courses);
    }
    const status = ruleStatus(neededCount(rule), satisfiedBy, statuses);
    const options =
      status === "missing"
        ? unique(rule.courses).filter((code) => !statuses.has(code))
        : [];
    return { label: ruleLabel(rule), status, satisfiedBy, options };
  });
  const creditsNeeded =
    section.credits ?? section.rules.reduce((sum, rule) => sum + ruleCredits(rule, courses), 0);
  return { name: section.name, creditsDone, creditsPlanned, creditsNeeded, rules };
}

/** Checklist status of every section of a program for the given plan. */
export function requirementProgress(
  program: Program,
  plan: PlanCourses,
  courses: CoursesFile,
): SectionProgress[] {
  const statuses = courseStatuses(plan);
  const assigned = assignCourses(program, statuses);
  return program.sections.map((section) =>
    sectionProgress(section, assigned, statuses, courses),
  );
}

import { requirementProgress } from "./requirementProgress";
import type { PlanCourses } from "./requirementProgress";
import type { CourseCode, CoursesFile, Plan, Program, ProgramType } from "./types";

export interface ProgramOverlap {
  programId: string;
  /** Plan courses (done or planned) that already count toward the program. */
  coursesAlreadyCounting: CourseCode[];
  creditsRemaining: number;
}

export type OverlapPlan = PlanCourses & Pick<Plan, "programIds">;

function overlapFor(program: Program, plan: OverlapPlan, courses: CoursesFile): ProgramOverlap {
  const sections = requirementProgress(program, plan, courses);
  return {
    programId: program.id,
    coursesAlreadyCounting: sections.flatMap((s) => s.rules.flatMap((r) => r.satisfiedBy)),
    creditsRemaining: sections.reduce(
      (sum, s) => sum + Math.max(0, s.creditsNeeded - s.creditsDone - s.creditsPlanned),
      0,
    ),
  };
}

/** Ranks programs of `type` not yet in the plan by fewest credits remaining, then most overlap, then id. */
export function rankProgramOverlap(
  plan: OverlapPlan,
  programs: Program[],
  courses: CoursesFile,
  type: ProgramType = "minor",
): ProgramOverlap[] {
  return programs
    .filter((program) => program.type === type && !plan.programIds.includes(program.id))
    .map((program) => overlapFor(program, plan, courses))
    .sort(
      (a, b) =>
        a.creditsRemaining - b.creditsRemaining ||
        b.coursesAlreadyCounting.length - a.coursesAlreadyCounting.length ||
        a.programId.localeCompare(b.programId),
    );
}

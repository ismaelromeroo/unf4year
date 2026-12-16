/** Shared data contracts. See docs/data-contracts.md for field semantics. */

/** "SUB 1234" or "SUB 1234L", exactly one space. */
export type CourseCode = string;
/** "YYYY10" spring, "YYYY50" summer, "YYYY80" fall. */
export type TermCode = string;
export type Season = "fall" | "spring" | "summer";
export type CourseLevel = "undergraduate" | "graduate";

export interface Course {
  code: CourseCode;
  subject: string;
  number: string;
  /** Catalog title with the general-education prefix (e.g. "(GM)") stripped. */
  title: string;
  /** Minimum credits. */
  credits: number;
  /** Maximum credits; set only for variable-credit courses. */
  creditsMax?: number;
  /** Plain text; labelled "Prerequisite:" / "Co-requisite:" lines are kept. */
  description: string;
  department: string;
  college: string;
  level: CourseLevel;
  attributes: string[];
}

export interface Offering {
  /** Ascending terms with at least one section. */
  terms: TermCode[];
  seasons: Record<Season, number>;
  /** Banner display names, e.g. "Last, First M.". */
  instructorsByTerm: Record<TermCode, string[]>;
  avgFillRate: number | null;
}

export type PrereqNode =
  | { and: PrereqNode[] }
  | { or: PrereqNode[] }
  | { course: CourseCode; minGrade?: string; coreq?: boolean }
  | { raw: string };

export type RequirementRule =
  | { type: "all"; courses: CourseCode[] }
  | { type: "select"; count: number; courses: CourseCode[]; label: string };

export interface RequirementSection {
  name: string;
  credits: number | null;
  rules: RequirementRule[];
}

export type ProgramType = "major" | "minor";

export interface Program {
  id: string;
  name: string;
  type: ProgramType;
  url: string;
  notes: string[];
  sections: RequirementSection[];
}

export interface Professor {
  rmpId: string;
  legacyId: number;
  firstName: string;
  lastName: string;
  department: string;
  avgRating: number | null;
  avgDifficulty: number | null;
  numRatings: number;
  wouldTakeAgainPercent: number | null;
}

/** Browser-only plan types (never written to public/data). */
export interface Semester {
  id: TermCode;
  courses: CourseCode[];
}

export interface CompletedCourse {
  code: CourseCode;
  grade: string | null;
  term: TermCode | null;
}

export interface Plan {
  programIds: string[];
  startTerm: TermCode;
  semesters: Semester[];
  completed: CompletedCourse[];
}

export interface ParseReport {
  prereqsParsed: number;
  prereqsRaw: number;
  prereqParseRate: number;
  unmatchedProfessors: string[];
  ambiguousProfessors: string[];
  failedPrograms: { url: string; reason: string }[];
}

export interface DatasetMeta {
  schemaVersion: 1;
  sample: boolean;
  /** ISO 8601 timestamp. */
  builtAt: string;
  catalogYear: string;
  termsCovered: TermCode[];
  counts: {
    courses: number;
    offerings: number;
    prereqs: number;
    programs: number;
    professors: number;
  };
  parseReport: ParseReport;
}

/** Keyed by course code. Missing key: not in the catalog. */
export type CoursesFile = Record<CourseCode, Course>;
/** Keyed by course code. Missing key: not offered in meta.termsCovered. */
export type OfferingsFile = Record<CourseCode, Offering>;
/** Keyed by course code. Missing key: no prerequisites. */
export type PrereqsFile = Record<CourseCode, PrereqNode>;
export type ProgramsFile = Program[];
/** Keyed by Banner display name "Last, First M.". */
export type ProfessorsFile = Record<string, Professor>;

export interface Dataset {
  courses: CoursesFile;
  offerings: OfferingsFile;
  prereqs: PrereqsFile;
  programs: ProgramsFile;
  professors: ProfessorsFile;
  meta: DatasetMeta;
}

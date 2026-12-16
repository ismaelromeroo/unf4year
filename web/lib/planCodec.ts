import LZString from "lz-string";
import { isPlan, PLAN_STORAGE_VERSION } from "./planStore";
import type { CompletedCourse, Plan, Semester } from "./types";

export const PLAN_FORMAT = "unf4year-plan";
export const PLAN_FORMAT_VERSION = PLAN_STORAGE_VERSION;
/** Longest accepted `#plan=` value, in characters. */
export const MAX_HASH_LENGTH = 20_000;
/** Longest accepted plan JSON, in characters (the same number of bytes for ASCII). */
export const MAX_JSON_LENGTH = 256 * 1024;

const MAX_SEMESTERS = 40;
const MAX_COURSES_PER_SEMESTER = 15;
const MAX_COMPLETED = 300;
const MAX_PROGRAMS = 10;
const MAX_STRING_LENGTH = 64;
const COURSE_CODE_PATTERN = /^[A-Z]{3} \d{4}[A-Z]?$/;
const HASH_KEY = "plan";

export type PlanImportErrorReason =
  | "empty"
  | "tooLarge"
  | "corrupt"
  | "notAPlan"
  | "newerVersion"
  | "unsupportedVersion"
  | "noEmbeddedPlan"
  | "pdfUnavailable";

export interface PlanImportError {
  reason: PlanImportErrorReason;
  /** Ready to show to the user. */
  message: string;
}

export type PlanImportResult =
  { ok: true; plan: Plan } | { ok: false; error: PlanImportError };

export interface PlanFile {
  format: typeof PLAN_FORMAT;
  version: number;
  exportedAt: string;
  catalogYear?: string;
  plan: Plan;
}

const ERROR_MESSAGES: Record<PlanImportErrorReason, string> = {
  empty: "There is no plan data to import.",
  tooLarge: "This plan is too large to import.",
  corrupt: "This plan data is damaged and could not be read.",
  notAPlan: "This is not a valid UNF 4-Year plan.",
  newerVersion:
    "This plan was made with a newer version of the app. Please reload and try again.",
  unsupportedVersion:
    "This plan was made with an old or unknown version and cannot be imported.",
  noEmbeddedPlan:
    "This PDF has no saved plan (it was probably re-saved or printed). Open the share link printed on it instead.",
  pdfUnavailable:
    "The PDF tools could not be loaded. Check your connection and try again.",
};

/** Builds a failed import result for `reason` with its user-facing message. */
export function importFailure(reason: PlanImportErrorReason): PlanImportResult {
  return { ok: false, error: { reason, message: ERROR_MESSAGES[reason] } };
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isShortString(value: string): boolean {
  return value.length <= MAX_STRING_LENGTH;
}

function isCourseCode(value: string): boolean {
  return COURSE_CODE_PATTERN.test(value);
}

function semesterWithinLimits(semester: Semester): boolean {
  return (
    semester.courses.length <= MAX_COURSES_PER_SEMESTER &&
    semester.courses.every(isCourseCode)
  );
}

function completedWithinLimits(entry: CompletedCourse): boolean {
  return (
    isCourseCode(entry.code) &&
    (entry.grade === null || isShortString(entry.grade))
  );
}

function withinLimits(plan: Plan): boolean {
  return (
    plan.semesters.length <= MAX_SEMESTERS &&
    plan.semesters.every(semesterWithinLimits) &&
    plan.completed.length <= MAX_COMPLETED &&
    plan.completed.every(completedWithinLimits) &&
    plan.programIds.length <= MAX_PROGRAMS &&
    plan.programIds.every(isShortString)
  );
}

/** Validates an untrusted value and rebuilds it from known fields only; null when invalid. */
export function sanitizePlan(value: unknown): Plan | null {
  if (!isPlan(value) || !withinLimits(value)) return null;
  return {
    programIds: [...value.programIds],
    startTerm: value.startTerm,
    semesters: value.semesters.map(({ id, courses }) => ({
      id,
      courses: [...courses],
    })),
    completed: value.completed.map(({ code, grade, term }) => ({
      code,
      grade,
      term,
    })),
  };
}

/** Rejects versions other than the current one; null when the version is acceptable. */
function versionFailure(version: unknown): PlanImportResult | null {
  if (
    typeof version !== "number" ||
    !Number.isInteger(version) ||
    version < PLAN_FORMAT_VERSION
  ) {
    return importFailure("unsupportedVersion");
  }
  return version > PLAN_FORMAT_VERSION ? importFailure("newerVersion") : null;
}

/** Decompresses a payload and parses its JSON; undefined when it is damaged. */
function parseCompressed(
  payload: string,
): { json: unknown } | { tooLarge: true } | undefined {
  try {
    const text = LZString.decompressFromEncodedURIComponent(payload);
    if (!text) return undefined;
    if (text.length > MAX_JSON_LENGTH) return { tooLarge: true };
    return { json: JSON.parse(text) as unknown };
  } catch {
    return undefined;
  }
}

function planFromJson(json: unknown): PlanImportResult {
  const plan = sanitizePlan(json);
  return plan ? { ok: true, plan } : importFailure("notAPlan");
}

/** Encodes a plan as a `#plan=<version>.<payload>` URL fragment. */
export function encodePlanToUrl(plan: Plan): string {
  const payload = LZString.compressToEncodedURIComponent(JSON.stringify(plan));
  return `#${HASH_KEY}=${PLAN_FORMAT_VERSION}.${payload}`;
}

/** Share link: `baseUrl` followed by the encoded plan fragment. */
export function buildShareUrl(plan: Plan, baseUrl: string): string {
  return `${baseUrl}${encodePlanToUrl(plan)}`;
}

/** Reads the `plan=` value of a hash; null when there is none. */
function planHashValue(hash: string): string | null {
  const fragment = hash.startsWith("#") ? hash.slice(1) : hash;
  const prefix = `${HASH_KEY}=`;
  const entry = fragment.split("&").find((part) => part.startsWith(prefix));
  return entry === undefined ? null : entry.slice(prefix.length);
}

/** Undoes percent-encoding added by messengers ("$" -> "%24"); the input when it is not valid. */
function percentDecoded(value: string): string {
  try {
    return decodeURIComponent(value);
  } catch {
    return value;
  }
}

/** Decodes a location hash; null when it carries no plan (a normal page load). */
export function decodePlanFromUrl(hash: string): PlanImportResult | null {
  const value = planHashValue(hash);
  if (value === null) return null;
  if (value === "") return importFailure("empty");
  if (value.length > MAX_HASH_LENGTH) return importFailure("tooLarge");
  const separator = value.indexOf(".");
  const rawVersion = separator === -1 ? "" : value.slice(0, separator);
  const version = /^\d+$/.test(rawVersion) ? Number(rawVersion) : null;
  const failure = versionFailure(version);
  if (failure) return failure;
  const parsed = parseCompressed(percentDecoded(value.slice(separator + 1)));
  if (!parsed) return importFailure("corrupt");
  return "tooLarge" in parsed
    ? importFailure("tooLarge")
    : planFromJson(parsed.json);
}

/** Pretty-printed JSON envelope of a plan. */
export function exportPlanJson(
  plan: Plan,
  options: { catalogYear?: string; now?: Date } = {},
): string {
  const file: PlanFile = {
    format: PLAN_FORMAT,
    version: PLAN_FORMAT_VERSION,
    exportedAt: (options.now ?? new Date()).toISOString(),
    catalogYear: options.catalogYear,
    plan,
  };
  return JSON.stringify(file, null, 2);
}

/** Parses and validates a JSON envelope; never throws. */
export function importPlanJson(text: string): PlanImportResult {
  if (text.length > MAX_JSON_LENGTH) return importFailure("tooLarge");
  let json: unknown;
  try {
    json = JSON.parse(text);
  } catch {
    return importFailure("corrupt");
  }
  if (!isRecord(json) || json.format !== PLAN_FORMAT)
    return importFailure("notAPlan");
  return versionFailure(json.version) ?? planFromJson(json.plan);
}

/** File name such as `unf4year-plan-2026-12-16.json`. */
export function planFileName(
  ext: "json" | "pdf",
  now: Date = new Date(),
): string {
  return `unf4year-plan-${now.toISOString().slice(0, 10)}.${ext}`;
}

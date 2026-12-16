import { create } from "zustand";
import { createJSONStorage, persist } from "zustand/middleware";
import type { StateStorage } from "zustand/middleware";
import { nextTermOfSeason } from "./terms";
import type {
  CompletedCourse,
  CourseCode,
  Plan,
  Season,
  Semester,
  TermCode,
} from "./types";

/**
 * Single source of truth for the student's plan, persisted to localStorage.
 *
 * The store is created with `skipHydration`, so server and first client render
 * agree. UI owner (issue #15): call `usePlanStore.persist.rehydrate()` once in a
 * useEffect on the client before relying on stored data. Any action called
 * before rehydrate() overwrites the saved plan in storage.
 */

export const PLAN_STORAGE_KEY = "unf4year-plan";
export const PLAN_STORAGE_VERSION = 1;

export interface PlanActions {
  addCourse: (code: CourseCode, semesterId: TermCode) => void;
  moveCourse: (code: CourseCode, from: TermCode, to: TermCode) => void;
  removeCourse: (code: CourseCode, semesterId: TermCode) => void;
  /** Adds the next semester of `season` after the last one; returns its id. */
  addSemester: (season: Season) => TermCode;
  removeSemester: (id: TermCode) => void;
  setPrograms: (programIds: string[]) => void;
  setCompleted: (completed: CompletedCourse[]) => void;
  setStartTerm: (term: TermCode) => void;
  replacePlan: (plan: Plan) => void;
  reset: () => void;
}

export type PlanState = Plan & PlanActions;

/** An empty plan starting at the upcoming fall term. */
export function emptyPlan(now: Date = new Date()): Plan {
  const fallYear = now.getMonth() < 8 ? now.getFullYear() : now.getFullYear() + 1;
  return { programIds: [], startTerm: `${fallYear}80`, semesters: [], completed: [] };
}

/** Picks the data fields of the state. In React, wrap with useShallow. */
export function selectPlan(state: Plan): Plan {
  const { programIds, startTerm, semesters, completed } = state;
  return { programIds, startTerm, semesters, completed };
}

const TERM_PATTERN = /^\d{4}(10|50|80)$/;

const isString = (value: unknown): value is string => typeof value === "string";
const isTerm = (value: unknown): value is TermCode =>
  isString(value) && TERM_PATTERN.test(value);
const isStringArray = (value: unknown): value is string[] =>
  Array.isArray(value) && value.every(isString);

function isSemester(value: unknown): value is Semester {
  const semester = value as Record<string, unknown> | null;
  return (
    typeof semester === "object" &&
    semester !== null &&
    isTerm(semester.id) &&
    isStringArray(semester.courses)
  );
}

function isCompletedCourse(value: unknown): value is CompletedCourse {
  const entry = value as Record<string, unknown> | null;
  return (
    typeof entry === "object" &&
    entry !== null &&
    isString(entry.code) &&
    (entry.grade === null || isString(entry.grade)) &&
    (entry.term === null || isTerm(entry.term))
  );
}

/** Type guard for the persisted plan shape. */
export function isPlan(value: unknown): value is Plan {
  const plan = value as Record<string, unknown> | null;
  return (
    typeof plan === "object" &&
    plan !== null &&
    isStringArray(plan.programIds) &&
    isTerm(plan.startTerm) &&
    Array.isArray(plan.semesters) &&
    plan.semesters.every(isSemester) &&
    Array.isArray(plan.completed) &&
    plan.completed.every(isCompletedCourse)
  );
}

const noopStorage: StateStorage = {
  getItem: () => null,
  setItem: () => {},
  removeItem: () => {},
};

/** localStorage in the browser, a no-op storage on the server. */
function browserStorage(): StateStorage {
  return typeof window === "undefined" ? noopStorage : window.localStorage;
}

function sortedSemesters(semesters: Semester[]): Semester[] {
  return [...semesters].sort((a, b) => (a.id < b.id ? -1 : a.id > b.id ? 1 : 0));
}

/** Copies semesters, keeping the first of duplicate ids and of duplicate courses. */
function dedupedSemesters(semesters: Semester[]): Semester[] {
  const seenIds = new Set<TermCode>();
  const seenCourses = new Set<CourseCode>();
  const result: Semester[] = [];
  for (const { id, courses } of semesters) {
    if (seenIds.has(id)) continue;
    seenIds.add(id);
    const unique = courses.filter((code) => !seenCourses.has(code) && seenCourses.add(code));
    result.push({ id, courses: unique });
  }
  return sortedSemesters(result);
}

/** Copies a plan and enforces the store invariants (unique ids, courses, programs). */
function copyPlan(plan: Plan): Plan {
  return {
    programIds: [...new Set(plan.programIds)],
    startTerm: plan.startTerm,
    semesters: dedupedSemesters(plan.semesters),
    completed: plan.completed.map((c) => ({ ...c })),
  };
}

function isPlanned(semesters: Semester[], code: CourseCode): boolean {
  return semesters.some((s) => s.courses.includes(code));
}

function mapSemester(
  semesters: Semester[],
  id: TermCode,
  update: (courses: CourseCode[]) => CourseCode[],
): Semester[] {
  return semesters.map((s) => (s.id === id ? { ...s, courses: update(s.courses) } : s));
}

/** Creates a plan store reading and writing through `getStorage`. */
export function createPlanStore(getStorage: () => StateStorage = browserStorage) {
  return create<PlanState>()(
    persist<PlanState, [], [], Plan>(
      (set, get) => ({
        ...emptyPlan(),
        addCourse: (code, semesterId) => {
          const { semesters } = get();
          if (!semesters.some((s) => s.id === semesterId)) return;
          if (isPlanned(semesters, code)) return;
          set({ semesters: mapSemester(semesters, semesterId, (c) => [...c, code]) });
        },
        moveCourse: (code, from, to) => {
          const { semesters } = get();
          const source = semesters.find((s) => s.id === from);
          if (from === to || !source?.courses.includes(code)) return;
          if (!semesters.some((s) => s.id === to)) return;
          const removed = mapSemester(semesters, from, (c) => c.filter((x) => x !== code));
          set({ semesters: mapSemester(removed, to, (c) => [...c, code]) });
        },
        removeCourse: (code, semesterId) => {
          const { semesters } = get();
          if (!semesters.find((s) => s.id === semesterId)?.courses.includes(code)) return;
          set({ semesters: mapSemester(semesters, semesterId, (c) => c.filter((x) => x !== code)) });
        },
        addSemester: (season) => {
          const { semesters, startTerm } = get();
          const last = semesters.at(-1);
          const id = last
            ? nextTermOfSeason(last.id, season)
            : nextTermOfSeason(startTerm, season, true);
          set({ semesters: sortedSemesters([...semesters, { id, courses: [] }]) });
          return id;
        },
        removeSemester: (id) => {
          const { semesters } = get();
          if (!semesters.some((s) => s.id === id)) return;
          set({ semesters: semesters.filter((s) => s.id !== id) });
        },
        setPrograms: (programIds) => set({ programIds: [...new Set(programIds)] }),
        setCompleted: (completed) => set({ completed: completed.map((c) => ({ ...c })) }),
        setStartTerm: (startTerm) => set({ startTerm }),
        replacePlan: (plan) => set(copyPlan(plan)),
        reset: () => set(emptyPlan()),
      }),
      {
        name: PLAN_STORAGE_KEY,
        version: PLAN_STORAGE_VERSION,
        storage: createJSONStorage(getStorage),
        partialize: selectPlan,
        skipHydration: true,
        // zustand calls migrate only when the stored version differs from
        // PLAN_STORAGE_VERSION. Version 1 is the first schema, so there is nothing to
        // migrate from: older or unknown versions are discarded.
        migrate: () => emptyPlan(),
        merge: (persisted, current) =>
          isPlan(persisted) ? { ...current, ...copyPlan(persisted) } : current,
      },
    ),
  );
}

export const usePlanStore = createPlanStore();

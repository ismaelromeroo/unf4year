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
 * useEffect on the client before relying on stored data.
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

/** Type guard for the persisted plan shape. */
function isPlan(value: unknown): value is Plan {
  if (typeof value !== "object" || value === null) return false;
  const plan = value as Record<string, unknown>;
  return (
    Array.isArray(plan.programIds) &&
    typeof plan.startTerm === "string" &&
    Array.isArray(plan.semesters) &&
    plan.semesters.every(
      (s) => typeof s?.id === "string" && Array.isArray(s.courses),
    ) &&
    Array.isArray(plan.completed)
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
  return [...semesters].sort((a, b) => a.id.localeCompare(b.id));
}

function copyPlan(plan: Plan): Plan {
  return {
    programIds: [...plan.programIds],
    startTerm: plan.startTerm,
    semesters: sortedSemesters(
      plan.semesters.map((s) => ({ id: s.id, courses: [...s.courses] })),
    ),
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
          set({
            semesters: mapSemester(get().semesters, semesterId, (c) =>
              c.filter((x) => x !== code),
            ),
          });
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
          set({ semesters: get().semesters.filter((s) => s.id !== id) });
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
        migrate: (persisted, version) =>
          version === PLAN_STORAGE_VERSION && isPlan(persisted) ? persisted : emptyPlan(),
        merge: (persisted, current) =>
          isPlan(persisted) ? { ...current, ...copyPlan(persisted) } : current,
      },
    ),
  );
}

export const usePlanStore = createPlanStore();

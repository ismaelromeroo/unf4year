import { afterEach, describe, expect, it, vi } from "vitest";
import type { StateStorage } from "zustand/middleware";
import {
  PLAN_STORAGE_KEY,
  createPlanStore,
  emptyPlan,
  selectPlan,
} from "./planStore";
import type { Plan } from "./types";

function memoryStorage(): StateStorage & { map: Map<string, string> } {
  const map = new Map<string, string>();
  return {
    map,
    getItem: (key) => map.get(key) ?? null,
    setItem: (key, value) => void map.set(key, value),
    removeItem: (key) => void map.delete(key),
  };
}

const START = "202580";

function newStore(storage: StateStorage = memoryStorage()) {
  const store = createPlanStore(() => storage);
  store.getState().setStartTerm(START);
  return store;
}

/** Store with semesters 202580 and 202610. */
function storeWithSemesters() {
  const store = newStore();
  store.getState().addSemester("fall");
  store.getState().addSemester("spring");
  return store;
}

const ids = (store: ReturnType<typeof newStore>) =>
  store.getState().semesters.map((s) => s.id);

afterEach(() => vi.unstubAllGlobals());

describe("emptyPlan", () => {
  it("starts at the upcoming fall", () => {
    expect(emptyPlan(new Date(2026, 2, 1)).startTerm).toBe("202680");
    expect(emptyPlan(new Date(2026, 11, 16)).startTerm).toBe("202780");
  });

  it("switches to next year on September 1", () => {
    expect(emptyPlan(new Date(2026, 7, 31)).startTerm).toBe("202680");
    expect(emptyPlan(new Date(2026, 8, 1)).startTerm).toBe("202780");
  });
});

describe("addSemester", () => {
  it("uses the start term when empty and returns the id", () => {
    const store = newStore();
    expect(store.getState().addSemester("fall")).toBe("202580");
    expect(ids(store)).toEqual(["202580"]);
  });

  it("starts at the next matching season when the start term differs", () => {
    const store = newStore();
    expect(store.getState().addSemester("spring")).toBe("202610");
  });

  it("adds each season after the last semester, staying sorted", () => {
    const store = storeWithSemesters();
    expect(store.getState().addSemester("summer")).toBe("202650");
    expect(store.getState().addSemester("fall")).toBe("202680");
    expect(ids(store)).toEqual(["202580", "202610", "202650", "202680"]);
  });
});

describe("addCourse", () => {
  it("adds a course to a semester", () => {
    const store = storeWithSemesters();
    store.getState().addCourse("COP 2220", "202580");
    expect(store.getState().semesters[0].courses).toEqual(["COP 2220"]);
  });

  it("ignores a missing semester", () => {
    const store = storeWithSemesters();
    store.getState().addCourse("COP 2220", "209980");
    expect(store.getState().semesters.every((s) => s.courses.length === 0)).toBe(true);
  });

  it("ignores a course already planned anywhere", () => {
    const store = storeWithSemesters();
    store.getState().addCourse("COP 2220", "202580");
    store.getState().addCourse("COP 2220", "202580");
    store.getState().addCourse("COP 2220", "202610");
    expect(store.getState().semesters.map((s) => s.courses)).toEqual([["COP 2220"], []]);
  });
});

describe("moveCourse", () => {
  it("moves a course to the end of the target", () => {
    const store = storeWithSemesters();
    store.getState().addCourse("COP 2220", "202580");
    store.getState().addCourse("MAC 2311", "202610");
    store.getState().moveCourse("COP 2220", "202580", "202610");
    expect(store.getState().semesters.map((s) => s.courses)).toEqual([
      [],
      ["MAC 2311", "COP 2220"],
    ]);
  });

  it("is a no-op for bad inputs", () => {
    const store = storeWithSemesters();
    store.getState().addCourse("COP 2220", "202580");
    const before = selectPlan(store.getState());
    store.getState().moveCourse("MAC 2311", "202580", "202610");
    store.getState().moveCourse("COP 2220", "202580", "209980");
    store.getState().moveCourse("COP 2220", "202580", "202580");
    store.getState().moveCourse("COP 2220", "209980", "202610");
    expect(selectPlan(store.getState())).toEqual(before);
  });
});

describe("removeCourse", () => {
  it("removes a course and ignores unknown ones", () => {
    const store = storeWithSemesters();
    store.getState().addCourse("COP 2220", "202580");
    store.getState().removeCourse("MAC 2311", "202580");
    store.getState().removeCourse("COP 2220", "209980");
    expect(store.getState().semesters[0].courses).toEqual(["COP 2220"]);
    store.getState().removeCourse("COP 2220", "202580");
    expect(store.getState().semesters[0].courses).toEqual([]);
  });
});

describe("removeSemester", () => {
  it("removes the semester with its courses", () => {
    const store = storeWithSemesters();
    store.getState().addCourse("COP 2220", "202580");
    store.getState().removeSemester("202580");
    expect(ids(store)).toEqual(["202610"]);
    store.getState().addCourse("COP 2220", "202610");
    expect(store.getState().semesters[0].courses).toEqual(["COP 2220"]);
  });

  it("ignores an unknown id", () => {
    const store = storeWithSemesters();
    store.getState().removeSemester("209980");
    expect(ids(store)).toHaveLength(2);
  });
});

describe("setPrograms, setCompleted, setStartTerm", () => {
  it("dedupes program ids", () => {
    const store = newStore();
    store.getState().setPrograms(["cs", "math", "cs"]);
    expect(store.getState().programIds).toEqual(["cs", "math"]);
  });

  it("replaces completed courses without touching semesters", () => {
    const store = storeWithSemesters();
    const completed = [{ code: "COP 2220", grade: "A", term: "202480" }];
    store.getState().setCompleted(completed);
    expect(store.getState().completed).toEqual(completed);
    expect(ids(store)).toHaveLength(2);
  });

  it("sets the start term", () => {
    const store = newStore();
    store.getState().setStartTerm("202680");
    expect(store.getState().startTerm).toBe("202680");
  });
});

describe("replacePlan", () => {
  it("copies the input and sorts semesters", () => {
    const store = newStore();
    const plan: Plan = {
      programIds: ["cs"],
      startTerm: "202480",
      semesters: [
        { id: "202610", courses: ["MAC 2311"] },
        { id: "202580", courses: [] },
      ],
      completed: [{ code: "COP 2220", grade: null, term: null }],
    };
    store.getState().replacePlan(plan);
    expect(ids(store)).toEqual(["202580", "202610"]);
    plan.semesters[0].courses.push("X 1");
    expect(store.getState().semesters[1].courses).toEqual(["MAC 2311"]);
    expect(store.getState().startTerm).toBe("202480");
  });
});

describe("reset", () => {
  it("restores the empty plan", () => {
    const store = storeWithSemesters();
    store.getState().setPrograms(["cs"]);
    store.getState().reset();
    expect(selectPlan(store.getState())).toEqual(emptyPlan());
  });
});

describe("persistence", () => {
  it("survives a reload and stores only versioned data", async () => {
    const storage = memoryStorage();
    const first = newStore(storage);
    first.getState().addSemester("fall");
    first.getState().addCourse("COP 2220", "202580");
    first.getState().setPrograms(["cs"]);

    const stored = JSON.parse(storage.map.get(PLAN_STORAGE_KEY) as string);
    expect(stored.version).toBe(1);
    expect(Object.keys(stored.state).sort()).toEqual(
      ["completed", "programIds", "semesters", "startTerm"],
    );

    const second = createPlanStore(() => storage);
    await second.persist.rehydrate();
    expect(selectPlan(second.getState())).toEqual(selectPlan(first.getState()));
    expect(typeof second.getState().addCourse).toBe("function");
  });
});

describe("migration and bad data", () => {
  async function rehydrateFrom(raw: string) {
    const storage = memoryStorage();
    storage.map.set(PLAN_STORAGE_KEY, raw);
    const store = createPlanStore(() => storage);
    await store.persist.rehydrate();
    return store;
  }

  const validState = {
    programIds: ["cs"],
    startTerm: "202580",
    semesters: [],
    completed: [],
  };

  it("keeps valid version 1 data", async () => {
    const store = await rehydrateFrom(JSON.stringify({ state: validState, version: 1 }));
    expect(store.getState().programIds).toEqual(["cs"]);
  });

  it.each([0, 99])("falls back to an empty plan for version %i", async (version) => {
    const store = await rehydrateFrom(JSON.stringify({ state: validState, version }));
    expect(store.getState().programIds).toEqual([]);
  });

  it("falls back for a broken shape", async () => {
    const store = await rehydrateFrom(
      JSON.stringify({ state: { programIds: "cs" }, version: 1 }),
    );
    expect(selectPlan(store.getState()).semesters).toEqual([]);
    expect(store.getState().programIds).toEqual([]);
  });

  it("falls back for invalid JSON", async () => {
    const store = await rehydrateFrom("{not json");
    expect(store.getState().programIds).toEqual([]);
    expect(typeof store.getState().reset).toBe("function");
  });
});

describe("server rendering", () => {
  it("creates a working store without window", () => {
    vi.stubGlobal("window", undefined);
    const store = createPlanStore();
    expect(store.persist).toBeDefined();
    store.getState().setPrograms(["cs"]);
    expect(store.getState().programIds).toEqual(["cs"]);
  });
});

describe("no-ops and immutability", () => {
  it("keeps the same semesters reference when nothing matches", () => {
    const store = storeWithSemesters();
    store.getState().addCourse("COP 2220", "202580");
    const before = store.getState().semesters;
    store.getState().removeCourse("MAC 2311", "202580");
    store.getState().removeCourse("COP 2220", "202610");
    store.getState().removeSemester("209980");
    expect(store.getState().semesters).toBe(before);
  });

  it("never mutates previous arrays", () => {
    const store = storeWithSemesters();
    const actions: Array<() => void> = [
      () => store.getState().addCourse("COP 2220", "202580"),
      () => store.getState().addCourse("MAC 2311", "202580"),
      () => store.getState().moveCourse("COP 2220", "202580", "202610"),
      () => store.getState().removeCourse("COP 2220", "202610"),
      () => store.getState().addSemester("summer"),
      () => store.getState().removeSemester("202650"),
      () => store.getState().setPrograms(["cs", "cs"]),
      () => store.getState().setCompleted([{ code: "A 1", grade: null, term: null }]),
    ];
    for (const act of actions) {
      const { semesters, programIds, completed } = store.getState();
      const snapshot = structuredClone({ semesters, programIds, completed });
      act();
      expect({ semesters, programIds, completed }).toEqual(snapshot);
    }
  });
});

describe("replacePlan invariants", () => {
  it("dedupes semester ids, courses and programs, first wins", () => {
    const store = newStore();
    store.getState().replacePlan({
      programIds: ["cs", "cs"],
      startTerm: "202580",
      semesters: [
        { id: "202610", courses: ["B 1", "A 1"] },
        { id: "202580", courses: ["A 1", "C 1", "C 1"] },
        { id: "202580", courses: ["D 1"] },
      ],
      completed: [],
    });
    expect(store.getState().programIds).toEqual(["cs"]);
    expect(store.getState().semesters).toEqual([
      { id: "202580", courses: ["C 1"] },
      { id: "202610", courses: ["B 1", "A 1"] },
    ]);
  });
});

describe("corrupt storage", () => {
  const base = { programIds: ["cs"], startTerm: "202580", semesters: [], completed: [] };
  const cases: Record<string, unknown> = {
    "non-string program id": { ...base, programIds: [1] },
    "bad start term": { ...base, startTerm: "2025" },
    "bad start term suffix": { ...base, startTerm: "202520" },
    "bad semester id": { ...base, semesters: [{ id: "x", courses: [] }] },
    "non-string course": { ...base, semesters: [{ id: "202580", courses: [1] }] },
    "non-object semester": { ...base, semesters: [null] },
    "non-object completed": { ...base, completed: ["COP 2220"] },
    "non-string completed code": { ...base, completed: [{ code: 1, grade: null, term: null }] },
    "bad completed grade": { ...base, completed: [{ code: "A 1", grade: 4, term: null }] },
    "bad completed term": { ...base, completed: [{ code: "A 1", grade: null, term: "x" }] },
  };

  it.each(Object.entries(cases))("falls back to an empty plan: %s", async (_name, state) => {
    const storage = memoryStorage();
    storage.map.set(PLAN_STORAGE_KEY, JSON.stringify({ state, version: 1 }));
    const store = createPlanStore(() => storage);
    await store.persist.rehydrate();
    expect(store.getState().programIds).toEqual([]);
    expect(store.getState().semesters).toEqual([]);
  });

  it("dedupes duplicates found in valid-shaped storage", async () => {
    const storage = memoryStorage();
    const state = {
      ...base,
      semesters: [
        { id: "202580", courses: ["A 1"] },
        { id: "202610", courses: ["A 1"] },
      ],
    };
    storage.map.set(PLAN_STORAGE_KEY, JSON.stringify({ state, version: 1 }));
    const store = createPlanStore(() => storage);
    await store.persist.rehydrate();
    expect(store.getState().semesters.map((s) => s.courses)).toEqual([["A 1"], []]);
  });
});

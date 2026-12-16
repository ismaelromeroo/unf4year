import { readFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import { beforeAll, describe, expect, it } from "vitest";
import { loadDataset } from "./data";
import type { JsonReader } from "./data";
import { FILLS_UP_THRESHOLD, validatePlan } from "./planValidation";
import type { ValidationData, ValidationPlan, Warning, WarningKind } from "./planValidation";
import type { CompletedCourse, Offering, PrereqNode } from "./types";

const dataRoot = fileURLToPath(new URL("../public/data/", import.meta.url));
const fsReader: JsonReader = async (relativePath) =>
  JSON.parse(await readFile(dataRoot + relativePath, "utf8"));

let data: ValidationData;
beforeAll(async () => {
  data = await loadDataset({ source: "sample", read: fsReader });
});

const done = (code: string, grade: string | null = "A"): CompletedCourse => ({
  code,
  grade,
  term: null,
});
const plan = (
  semesters: Record<string, string[]>,
  completed: CompletedCourse[] = [],
): ValidationPlan => ({
  semesters: Object.entries(semesters).map(([id, courses]) => ({ id, courses })),
  completed,
});
const kinds = (warnings: Warning[]): WarningKind[] => warnings.map((w) => w.kind);
const MAA_PREREQS = [done("MAC 2313"), done("MAS 3105"), done("MHF 3202")];

function warningsFor(p: ValidationPlan, term: string, code: string, d = data): Warning[] {
  return validatePlan(p, d)[term][code];
}

describe("offSeason", () => {
  it("flags MAA 4211 in spring", () => {
    const warnings = warningsFor(plan({ "202610": ["MAA 4211"] }, MAA_PREREQS), "202610", "MAA 4211");
    expect(warnings).toEqual([{ kind: "offSeason", season: "spring", offeredSeasons: ["fall"] }]);
  });

  it("does not flag MAA 4211 in fall", () => {
    expect(warningsFor(plan({ "202680": ["MAA 4211"] }, MAA_PREREQS), "202680", "MAA 4211")).toEqual([]);
  });

  it("reports an empty offered list for a course with no offering", () => {
    const warnings = warningsFor(plan({ "202680": ["STA 4906"] }), "202680", "STA 4906");
    expect(warnings).toEqual([{ kind: "offSeason", season: "fall", offeredSeasons: [] }]);
  });

  it("skips the check when the semester id is malformed", () => {
    expect(warningsFor(plan({ "fall-2026": ["MAA 4211"] }, MAA_PREREQS), "fall-2026", "MAA 4211")).toEqual([]);
  });
});

describe("missingPrereq", () => {
  it("reports only the unmet leaf of an and", () => {
    const p = plan({ "202680": ["MAA 4211"] }, [done("MAC 2313"), done("MAS 3105")]);
    expect(warningsFor(p, "202680", "MAA 4211")).toEqual([
      { kind: "missingPrereq", unmet: { course: "MHF 3202", minGrade: "C" } },
    ]);
  });

  it("accepts a prerequisite planned in an earlier semester", () => {
    const p = plan(
      { "202610": ["MHF 3202"], "202680": ["MAA 4211"] },
      [done("MAC 2313"), done("MAS 3105")],
    );
    expect(kinds(warningsFor(p, "202680", "MAA 4211"))).toEqual([]);
  });

  it("rejects a prerequisite planned in the same semester", () => {
    const p = plan({ "202680": ["MHF 3202", "MAA 4211"] }, [done("MAC 2313"), done("MAS 3105")]);
    expect(kinds(warningsFor(p, "202680", "MAA 4211"))).toEqual(["missingPrereq"]);
  });

  it("rejects a prerequisite planned in a later semester", () => {
    const p = plan({ "202680": ["MAA 4211"], "202710": ["MHF 3202"] }, [
      done("MAC 2313"),
      done("MAS 3105"),
    ]);
    expect(kinds(warningsFor(p, "202680", "MAA 4211"))).toEqual(["missingPrereq"]);
  });

  it.each([
    ["D", false],
    ["C-", false],
    ["C", true],
    ["A", true],
    [null, true],
  ])("grade %s against minimum C meets: %s", (grade, meets) => {
    const p = plan({ "202680": ["MAA 4211"] }, [done("MAC 2313"), done("MAS 3105"), done("MHF 3202", grade)]);
    expect(kinds(warningsFor(p, "202680", "MAA 4211"))).toEqual(meets ? [] : ["missingPrereq"]);
  });

  it("treats W as not taken even without a minimum grade", () => {
    const p = plan({ "202610": ["STA 4321"] }, [done("MAC 2312", "W")]);
    expect(kinds(warningsFor(p, "202610", "STA 4321"))).toEqual(["rawPrereq"]);
  });

  it("accepts any other grade, such as transfer credit, when no minimum is set", () => {
    const p = plan({ "202610": ["STA 4321"] }, [done("MAC 2312", "TR")]);
    expect(warningsFor(p, "202610", "STA 4321")).toEqual([]);
  });

  it("counts completed courses as taken before every planned semester", () => {
    const p = plan({ "202610": ["MAA 4212"], "202680": ["MAA 4211"] }, MAA_PREREQS);
    expect(kinds(warningsFor(p, "202680", "MAA 4211"))).toEqual([]);
  });
});

describe("rawPrereq", () => {
  it("allows a same-semester co-requisite but still reports the raw text", () => {
    const p = plan({ "202680": ["CHM 2045", "CHM 2045L"] });
    expect(warningsFor(p, "202680", "CHM 2045")).toEqual([
      { kind: "rawPrereq", text: ["Appropriate placement score"] },
      { kind: "fillsUp", avgFillRate: 0.9 },
    ]);
  });

  it("reports both missing co-requisite and raw text without the lab", () => {
    const p = plan({ "202680": ["CHM 2045"] });
    expect(warningsFor(p, "202680", "CHM 2045").slice(0, 2)).toEqual([
      { kind: "missingPrereq", unmet: { course: "CHM 2045L", coreq: true } },
      { kind: "rawPrereq", text: ["Appropriate placement score"] },
    ]);
  });

  it("is silent for an or satisfied by its course branch", () => {
    const p = plan({ "202610": ["STA 4321"] }, [done("MAC 2312")]);
    expect(warningsFor(p, "202610", "STA 4321")).toEqual([]);
  });

  it("warns raw only for an or with an unmet course and a raw branch", () => {
    const p = plan({ "202610": ["STA 4321"] });
    expect(warningsFor(p, "202610", "STA 4321")).toEqual([
      { kind: "rawPrereq", text: ["approval of the department"] },
    ]);
  });

  it("always warns for a bare raw prerequisite", () => {
    const p = plan({ "202680": ["STA 4945"] });
    expect(warningsFor(p, "202680", "STA 4945")).toEqual([
      { kind: "rawPrereq", text: ["Senior standing"] },
    ]);
  });
});

describe("fillsUp", () => {
  it.each(["STA 2023", "MAS 3105"])("warns for %s", (code) => {
    const p = plan({ "202680": [code] }, [done("MAC 2311"), done("MAC 2312"), done("MAC 2313")]);
    expect(kinds(warningsFor(p, "202680", code))).toContain("fillsUp");
  });

  it.each(["STA 4502", "MAA 4211"])("does not warn for %s", (code) => {
    const p = plan({ "202680": [code] }, MAA_PREREQS);
    expect(kinds(warningsFor(p, "202680", code))).not.toContain("fillsUp");
  });

  it("warns at the threshold but not just below it", () => {
    const offeringWith = (avgFillRate: number): Offering => ({
      terms: [],
      seasons: { fall: 1, spring: 1, summer: 1 },
      instructorsByTerm: {},
      avgFillRate,
    });
    const d: ValidationData = {
      prereqs: {},
      offerings: {
        "BELOW 1": offeringWith(FILLS_UP_THRESHOLD - 0.01),
        "AT 1": offeringWith(FILLS_UP_THRESHOLD),
      },
    };
    const result = validatePlan(plan({ "202680": ["BELOW 1", "AT 1"] }), d)["202680"];
    expect(result["BELOW 1"]).toEqual([]);
    expect(result["AT 1"]).toEqual([{ kind: "fillsUp", avgFillRate: FILLS_UP_THRESHOLD }]);
  });
});

describe("prereq tree shapes", () => {
  const synthetic = (tree: PrereqNode): ValidationData => ({
    prereqs: { "XXX 1000": tree },
    offerings: {
      "XXX 1000": {
        terms: [],
        seasons: { fall: 1, spring: 1, summer: 1 },
        instructorsByTerm: {},
        avgFillRate: null,
      },
    },
  });
  const course = (code: string): PrereqNode => ({ course: code });
  const unmetOf = (tree: PrereqNode, completed: string[]) => {
    const p = plan({ "202680": ["XXX 1000"] }, completed.map((c) => done(c)));
    return warningsFor(p, "202680", "XXX 1000", synthetic(tree)).find((w) => w.kind === "missingPrereq");
  };

  it("keeps every branch of an unmet or", () => {
    const tree: PrereqNode = { or: [course("A 1"), course("B 1")] };
    expect(unmetOf(tree, [])).toEqual({ kind: "missingPrereq", unmet: tree });
  });

  it("drops met children of an and and collapses to a single leaf", () => {
    const tree: PrereqNode = { and: [course("A 1"), course("B 1")] };
    expect(unmetOf(tree, ["A 1"])).toEqual({ kind: "missingPrereq", unmet: course("B 1") });
  });

  it("does not crash on empty groups", () => {
    expect(unmetOf({ and: [] }, [])).toBeUndefined();
    expect(unmetOf({ or: [] }, [])).toEqual({ kind: "missingPrereq", unmet: { or: [] } });
  });

  it("satisfies a co-requisite from an earlier semester but not a later one", () => {
    const d = synthetic({ course: "A 1", coreq: true });
    const earlier = plan({ "202610": ["A 1"], "202680": ["XXX 1000"] });
    const later = plan({ "202680": ["XXX 1000"], "202710": ["A 1"] });
    expect(kinds(warningsFor(earlier, "202680", "XXX 1000", d))).toEqual([]);
    expect(kinds(warningsFor(later, "202680", "XXX 1000", d))).toEqual(["missingPrereq"]);
  });

  it("passes a retake when a failing attempt precedes a passing one", () => {
    const p = plan({ "202680": ["MAA 4211"] }, [
      done("MAC 2313"),
      done("MAS 3105"),
      done("MHF 3202", "F"),
      done("MHF 3202", "B"),
    ]);
    expect(kinds(warningsFor(p, "202680", "MAA 4211"))).toEqual([]);
  });

  it("accepts a grade outside the scale even with a minimum", () => {
    const p = plan({ "202680": ["MAA 4211"] }, [done("MAC 2313"), done("MAS 3105"), done("MHF 3202", "TR")]);
    expect(kinds(warningsFor(p, "202680", "MAA 4211"))).toEqual([]);
  });

  it("falls back to the pass check for an unknown minimum grade", () => {
    const tree: PrereqNode = { course: "A 1", minGrade: "Z" };
    const passing = plan({ "202680": ["XXX 1000"] }, [done("A 1", "D")]);
    const failing = plan({ "202680": ["XXX 1000"] }, [done("A 1", "F")]);
    expect(kinds(warningsFor(passing, "202680", "XXX 1000", synthetic(tree)))).toEqual([]);
    expect(kinds(warningsFor(failing, "202680", "XXX 1000", synthetic(tree)))).toEqual(["missingPrereq"]);
  });

  it("reports raw text only from the unsatisfied part of the tree", () => {
    const tree: PrereqNode = {
      and: [{ raw: "A" }, { or: [course("X 1"), { raw: "B" }] }],
    };
    const p = plan({ "202680": ["XXX 1000"] }, [done("X 1")]);
    const warnings = warningsFor(p, "202680", "XXX 1000", synthetic(tree));
    expect(warnings).toEqual([{ kind: "rawPrereq", text: ["A"] }]);
  });

  it("prunes nested groups", () => {
    const tree: PrereqNode = {
      and: [course("A 1"), { or: [course("B 1"), { and: [course("C 1"), course("D 1")] }] }],
    };
    expect(unmetOf(tree, ["A 1", "C 1"])).toEqual({
      kind: "missingPrereq",
      unmet: { or: [course("B 1"), course("D 1")] },
    });
  });
});

describe("validatePlan", () => {
  it("returns an empty object for an empty plan", () => {
    expect(validatePlan(plan({}), data)).toEqual({});
  });

  it("gives every semester and course a key, with [] when clean", () => {
    const p = plan({ "202680": ["STA 4502"], "202710": [] }, []);
    expect(validatePlan(p, data)).toEqual({ "202680": { "STA 4502": [] }, "202710": {} });
  });

  it("orders warnings missingPrereq, rawPrereq, offSeason, fillsUp", () => {
    const d: ValidationData = {
      prereqs: { "XXX 1000": { and: [{ course: "A 1" }, { raw: "text" }] } },
      offerings: {
        "XXX 1000": { terms: [], seasons: { fall: 1, spring: 0, summer: 0 }, instructorsByTerm: {}, avgFillRate: 1 },
      },
    };
    const warnings = warningsFor(plan({ "202610": ["XXX 1000"] }), "202610", "XXX 1000", d);
    expect(kinds(warnings)).toEqual(["missingPrereq", "rawPrereq", "offSeason", "fillsUp"]);
  });

  it("orders semesters by id, not array position", () => {
    const forward = plan({ "202610": ["MHF 3202"], "202680": ["MAA 4211"] }, [done("MAC 2313"), done("MAS 3105")]);
    const reversed = { ...forward, semesters: [...forward.semesters].reverse() };
    expect(validatePlan(reversed, data)).toEqual(validatePlan(forward, data));
    expect(kinds(warningsFor(reversed, "202680", "MAA 4211"))).toEqual([]);
  });

  it("pins duplicate semester ids: the later entry wins and sees the earlier one's courses", () => {
    const p = plan({}, [done("MAC 2313"), done("MAS 3105")]);
    p.semesters.push({ id: "202680", courses: ["MHF 3202"] }, { id: "202680", courses: ["MAA 4211"] });
    const result = validatePlan(p, data);
    expect(Object.keys(result["202680"])).toEqual(["MAA 4211"]);
    expect(kinds(result["202680"]["MAA 4211"])).toEqual([]);
  });

  it("does not mutate deep-frozen inputs", () => {
    const deepFreeze = <T>(value: T): T => {
      if (typeof value === "object" && value !== null && !Object.isFrozen(value)) {
        Object.freeze(value);
        Object.values(value).forEach(deepFreeze);
      }
      return value;
    };
    const outOfOrder = plan({ "202680": ["MAA 4211"], "202610": ["MHF 3202"] }, MAA_PREREQS);
    const frozenPlan = deepFreeze(structuredClone(outOfOrder));
    const frozenData = deepFreeze(structuredClone(data));
    expect(() => validatePlan(frozenPlan, frozenData)).not.toThrow();
  });
});

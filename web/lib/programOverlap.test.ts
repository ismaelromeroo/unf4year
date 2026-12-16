import { readFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import { loadDataset } from "./data";
import type { JsonReader } from "./data";
import { rankProgramOverlap } from "./programOverlap";
import type { OverlapPlan } from "./programOverlap";
import type { CourseCode, Program } from "./types";

const dataRoot = fileURLToPath(new URL("../public/data/", import.meta.url));
const fsReader: JsonReader = async (relativePath) =>
  JSON.parse(await readFile(dataRoot + relativePath, "utf8"));
const { courses, programs } = await loadDataset({ source: "sample", read: fsReader });

const plan = (done: CourseCode[], programIds: string[] = []): OverlapPlan => ({
  programIds,
  semesters: [],
  completed: done.map((code) => ({ code, grade: "A", term: null })),
});
const ids = (p: OverlapPlan, type?: "major" | "minor") =>
  rankProgramOverlap(p, programs, courses, type).map((o) => o.programId);

const mathPlan = plan(["MAC 2311", "MAC 2312", "MAC 2313", "MAS 3105", "MHF 3202", "COP 2220"]);

describe("rankProgramOverlap", () => {
  it("ranks the Math minor closest, then the Computing minor", () => {
    const ranked = rankProgramOverlap(mathPlan, programs, courses);
    expect(ranked.map((o) => o.programId)).toEqual(["COAS-MINORMATH", "CCEC-MINORCCISF"]);
    expect(ranked[0]).toEqual({
      programId: "COAS-MINORMATH",
      coursesAlreadyCounting: ["MAC 2311", "MAC 2312", "MAC 2313", "MAS 3105", "MHF 3202"],
      creditsRemaining: 0,
    });
    expect(ranked[1]).toMatchObject({
      coursesAlreadyCounting: ["COP 2220"],
      creditsRemaining: 9,
    });
  });

  it("flips the ranking when the plan favors Computing", () => {
    const computing = plan(["COP 2220", "COP 3503", "COT 3100", "COP 3530", "MAC 2311"]);
    expect(ids(computing)).toEqual(["CCEC-MINORCCISF", "COAS-MINORMATH"]);
  });

  it("filters by program type", () => {
    expect(ids(mathPlan, "major")).toEqual(["COAS-BSASTA"]);
  });

  it("excludes programs already in the plan", () => {
    expect(ids(plan([], ["COAS-MINORMATH"]))).toEqual(["CCEC-MINORCCISF"]);
  });

  it("counts planned courses toward overlap and credits remaining", () => {
    const planned: OverlapPlan = {
      programIds: [],
      completed: [],
      semesters: [{ id: "202680", courses: ["MAC 2311", "MAC 2312", "MAC 2313", "MAS 3105", "MHF 3202"] }],
    };
    expect(rankProgramOverlap(planned, programs, courses)[0]).toEqual({
      programId: "COAS-MINORMATH",
      coursesAlreadyCounting: ["MAC 2311", "MAC 2312", "MAC 2313", "MAS 3105", "MHF 3202"],
      creditsRemaining: 0,
    });
  });

  const custom = (id: string, credits: number | null, ...codes: CourseCode[]): Program => ({
    id,
    name: id,
    type: "minor",
    url: "",
    notes: [],
    sections: [{ name: "S", credits, rules: [{ type: "all", courses: codes }] }],
  });

  it("breaks credit ties by overlap even when the later id has more overlap", () => {
    // Both have 4 credits remaining; "B" counts MAC 2311, "A" counts nothing.
    const a = custom("A", 4, "MAC 2312");
    const b = custom("B", 8, "MAC 2311");
    const ranked = rankProgramOverlap(plan(["MAC 2311"]), [a, b], courses);
    expect(ranked.map((o) => [o.programId, o.creditsRemaining])).toEqual([
      ["B", 4],
      ["A", 4],
    ]);
  });

  it("falls back to program id when credits and overlap tie", () => {
    const ranked = rankProgramOverlap(plan([]), [custom("B", 4), custom("A", 4)], courses);
    expect(ranked.map((o) => o.programId)).toEqual(["A", "B"]);
  });
});

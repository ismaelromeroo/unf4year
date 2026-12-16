import { readFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import { loadDataset } from "./data";
import type { JsonReader } from "./data";
import { courseStatuses, requirementProgress, ruleLabel } from "./requirementProgress";
import type { PlanCourses } from "./requirementProgress";
import type { CourseCode, Program, RequirementRule } from "./types";

const dataRoot = fileURLToPath(new URL("../public/data/", import.meta.url));
const fsReader: JsonReader = async (relativePath) =>
  JSON.parse(await readFile(dataRoot + relativePath, "utf8"));
const dataset = await loadDataset({ source: "sample", read: fsReader });
const { courses } = dataset;
const statistics = dataset.programs.find((p) => p.id === "COAS-BSASTA")!;

const plan = (done: CourseCode[] = [], planned: CourseCode[] = []): PlanCourses => ({
  completed: done.map((code) => ({ code, grade: "A", term: null })),
  semesters: [{ id: "202680", courses: planned }],
});

const progress = (p: PlanCourses, program: Program = statistics) =>
  requirementProgress(program, p, courses);

const all = (...codes: CourseCode[]): RequirementRule => ({ type: "all", courses: codes });
const select = (count: number, ...codes: CourseCode[]): RequirementRule => ({
  type: "select",
  count,
  courses: codes,
  label: "x",
});
const madeUp = (...rules: RequirementRule[]): Program => ({
  id: "TEST",
  name: "Test",
  type: "minor",
  url: "",
  notes: [],
  sections: [{ name: "Only", credits: null, rules }],
});

describe("courseStatuses", () => {
  it("lets done win over planned regardless of grade", () => {
    const p = plan([], ["MAC 2311", "MAC 2312"]);
    p.completed.push({ code: "MAC 2311", grade: "F", term: null });
    expect([...courseStatuses(p)]).toEqual([
      ["MAC 2311", "done"],
      ["MAC 2312", "planned"],
    ]);
  });
});

describe("ruleLabel", () => {
  it("labels all rules", () => {
    expect(ruleLabel(all("MAC 2311"))).toBe("Take MAC 2311");
    expect(ruleLabel(all("MAC 2311", "MAC 2312", "MAC 2313"))).toBe("Take all 3 MAC courses");
    expect(ruleLabel(all("MAC 2311", "STA 3163", "STA 3164", "STA 4321", "STA 4322", "MAS 3105"))).toBe(
      "Take all 6 courses",
    );
  });

  it("labels select rules with subject and plurals", () => {
    const sta = ["STA 4202", "STA 4222", "STA 4502", "STA 4504", "STA 4664", "STA 4853"];
    expect(ruleLabel(select(1, ...sta))).toBe("Pick 1 STA course from these 6");
    expect(ruleLabel(select(2, ...sta))).toBe("Pick 2 STA courses from these 6");
    expect(ruleLabel(select(1, "MAA 4211", "MAP 4231", "MAS 4301", "MHF 3202"))).toBe(
      "Pick 1 course from these 4",
    );
  });

  it("uses the all label when count covers every option", () => {
    expect(ruleLabel(select(2, "MAC 2311", "MAC 2312"))).toBe("Take all 2 MAC courses");
  });

  it("dedupes codes", () => {
    expect(ruleLabel(all("MAC 2311", "MAC 2311"))).toBe("Take MAC 2311");
  });
});

describe("requirementProgress on Statistics BS", () => {
  it("reports everything missing for an empty plan", () => {
    const sections = progress(plan());
    expect(sections.map((s) => s.name)).toEqual([
      "Prerequisites",
      "Major Requirements",
      "Statistics Electives",
      "Mathematics Elective",
    ]);
    expect(sections.map((s) => s.creditsNeeded)).toEqual([12, 23, 6, 3]);
    for (const section of sections) {
      expect([section.creditsDone, section.creditsPlanned]).toEqual([0, 0]);
      for (const rule of section.rules) expect(rule.status).toBe("missing");
    }
    expect(sections[0].rules[0].options).toEqual(["MAC 2311", "MAC 2312", "MAC 2313"]);
  });

  it("marks the prerequisites rule planned when some courses are only planned", () => {
    const [prereqs] = progress(plan(["MAC 2311", "MAC 2312"], ["MAC 2313"]));
    expect(prereqs.rules[0]).toMatchObject({ status: "planned", options: [] });
    expect(prereqs.rules[0].satisfiedBy).toEqual(["MAC 2311", "MAC 2312", "MAC 2313"]);
    expect([prereqs.creditsDone, prereqs.creditsPlanned]).toEqual([8, 4]);
  });

  it("marks the prerequisites rule done and lists options when missing", () => {
    expect(progress(plan(["MAC 2311", "MAC 2312", "MAC 2313"]))[0].rules[0].status).toBe("done");
    const [prereqs] = progress(plan(["MAC 2311"]));
    expect(prereqs.rules[0]).toMatchObject({
      status: "missing",
      satisfiedBy: ["MAC 2311"],
      options: ["MAC 2312", "MAC 2313"],
    });
  });

  it("tracks select rules", () => {
    const electives = (p: PlanCourses) => progress(p)[2];
    expect(electives(plan(["STA 4202"], ["STA 4502"])).rules[0].status).toBe("planned");
    const three = electives(plan(["STA 4202", "STA 4222", "STA 4502"]));
    expect(three.rules[0]).toMatchObject({
      status: "done",
      satisfiedBy: ["STA 4202", "STA 4222"],
      options: [],
    });
    expect(three.creditsDone).toBe(6);
    expect(electives(plan(["STA 4202"])).rules[0].status).toBe("missing");
  });

  it("counts a course that is done and planned once, as done", () => {
    const [prereqs] = progress(plan(["MAC 2311"], ["MAC 2311"]));
    expect([prereqs.creditsDone, prereqs.creditsPlanned]).toEqual([4, 0]);
  });
});

describe("assignment", () => {
  it("uses a course for at most one rule per program", () => {
    const program = madeUp(all("MAC 2311"), select(1, "MAC 2311", "MAC 2312"));
    const [section] = progress(plan(["MAC 2311"]), program);
    expect(section.rules[0].status).toBe("done");
    expect(section.rules[1]).toMatchObject({ status: "missing", options: ["MAC 2312"] });
    expect(section.creditsDone).toBe(4);
  });

  it("assigns select rules deterministically regardless of plan order", () => {
    const program = madeUp(select(1, "MAC 2311", "MAC 2312"), select(1, "MAC 2311"));
    for (const done of [["MAC 2311", "MAC 2312"], ["MAC 2312", "MAC 2311"]]) {
      const [section] = progress(plan(done), program);
      expect(section.rules[0].satisfiedBy).toEqual(["MAC 2312"]);
      expect(section.rules[1].satisfiedBy).toEqual(["MAC 2311"]);
    }
  });

  it("prefers done over planned when both could fill a select rule", () => {
    const program = madeUp(select(1, "MAC 2311", "MAC 2312"));
    const [section] = progress(plan(["MAC 2312"], ["MAC 2311"]), program);
    expect(section.rules[0]).toMatchObject({ status: "done", satisfiedBy: ["MAC 2312"] });
  });

  it("puts fewer later uses ahead of done-over-planned (pinned precedence)", () => {
    const program = madeUp(select(1, "MAC 2311", "MAC 2312"), select(1, "MAC 2312"));
    const [section] = progress(plan(["MAC 2312"], ["MAC 2311"]), program);
    expect(section.rules[0]).toMatchObject({ status: "planned", satisfiedBy: ["MAC 2311"] });
    expect(section.rules[1]).toMatchObject({ status: "done", satisfiedBy: ["MAC 2312"] });
  });

  it("lets a count-2 select share courses with a later select rule", () => {
    const program = madeUp(
      select(2, "MAC 2313", "MAC 2311", "MAC 2312"),
      select(1, "MAC 2313"),
    );
    const [section] = progress(plan(["MAC 2313", "MAC 2312", "MAC 2311"]), program);
    expect(section.rules[0]).toMatchObject({
      status: "done",
      satisfiedBy: ["MAC 2311", "MAC 2312"],
    });
    expect(section.rules[1].satisfiedBy).toEqual(["MAC 2313"]);
  });

  it("derives creditsNeeded from the cheapest options of a select rule", () => {
    const program = madeUp(
      select(2, "MAC 2311", "STA 4202", "MAS 3105"),
      select(1, "MAC 2312", "STA 4222"),
    );
    const [section] = progress(plan(), program);
    expect(section.creditsNeeded).toBe(3 + 4 + 3);
  });

  it("treats select count 0 or less as needing nothing", () => {
    for (const count of [0, -1]) {
      const [section] = progress(plan(), madeUp(select(count, "MAC 2311", "MAC 2312")));
      expect(section.rules[0]).toMatchObject({ status: "done", satisfiedBy: [] });
      expect(section.creditsNeeded).toBe(0);
    }
  });

  it("labels a rule with no courses without saying 0", () => {
    expect(ruleLabel(all())).toBe("No courses required");
    expect(ruleLabel(select(1))).toBe("No courses required");
    expect(ruleLabel(select(0, "MAC 2311", "MAC 2312"))).toBe("No courses required");
    expect(ruleLabel(select(-1, "MAC 2311", "MAC 2312"))).toBe("No courses required");
  });

  it("handles unknown course codes as zero credits that still satisfy a rule", () => {
    const program = madeUp(all("ZZZ 9999"));
    const [section] = progress(plan(["ZZZ 9999"]), program);
    expect(section.rules[0].status).toBe("done");
    expect([section.creditsDone, section.creditsNeeded]).toEqual([0, 0]);
  });

  it("handles duplicate codes inside a rule", () => {
    const program = madeUp(all("MAC 2311", "MAC 2311"));
    const [section] = progress(plan(["MAC 2311"]), program);
    expect(section.rules[0]).toMatchObject({ status: "done", satisfiedBy: ["MAC 2311"] });
    expect([section.creditsDone, section.creditsNeeded]).toEqual([4, 4]);
  });
});

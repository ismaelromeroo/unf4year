import { readFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import { afterEach, describe, expect, it, vi } from "vitest";
import { defaultDataSource, loadDataset, loadMeta } from "./data";
import type { JsonReader } from "./data";
import type { PrereqNode, RequirementRule } from "./types";

const dataRoot = fileURLToPath(new URL("../public/data/", import.meta.url));
const fsReader: JsonReader = async (relativePath) =>
  JSON.parse(await readFile(dataRoot + relativePath, "utf8"));

const load = () => loadDataset({ source: "sample", read: fsReader });

function collectPrereqCodes(node: PrereqNode): string[] {
  if ("and" in node) return node.and.flatMap(collectPrereqCodes);
  if ("or" in node) return node.or.flatMap(collectPrereqCodes);
  return "course" in node ? [node.course] : [];
}

function flattenNodes(node: PrereqNode): PrereqNode[] {
  if ("and" in node) return [node, ...node.and.flatMap(flattenNodes)];
  if ("or" in node) return [node, ...node.or.flatMap(flattenNodes)];
  return [node];
}

afterEach(() => vi.unstubAllEnvs());

describe("loaders", () => {
  it("loads the sample dataset", async () => {
    const data = await load();
    expect(Object.keys(data).sort()).toEqual(
      ["courses", "meta", "offerings", "prereqs", "professors", "programs"],
    );
    expect(data.meta.sample).toBe(true);
  });

  it("reads sample/ paths for sample and root paths for real", async () => {
    const read = vi.fn<JsonReader>(fsReader);
    await loadMeta({ source: "sample", read });
    expect(read).toHaveBeenCalledWith("sample/meta.json");
    const realRead = vi.fn<JsonReader>(async () => ({}));
    await loadMeta({ source: "real", read: realRead });
    expect(realRead).toHaveBeenCalledWith("meta.json");
  });

  it("resolves the default data source from the environment", () => {
    vi.stubEnv("NEXT_PUBLIC_DATA_SOURCE", "");
    expect(defaultDataSource()).toBe("sample");
    vi.stubEnv("NEXT_PUBLIC_DATA_SOURCE", "real");
    expect(defaultDataSource()).toBe("real");
    vi.stubEnv("NEXT_PUBLIC_DATA_SOURCE", "sample");
    expect(defaultDataSource()).toBe("sample");
    vi.stubEnv("NEXT_PUBLIC_DATA_SOURCE", "bogus");
    expect(() => defaultDataSource()).toThrow(/NEXT_PUBLIC_DATA_SOURCE/);
  });
});

describe("sample courses", () => {
  it("has well-formed courses", async () => {
    const { courses } = await load();
    const entries = Object.entries(courses);
    expect(entries.length).toBeGreaterThanOrEqual(38);
    expect(entries.length).toBeLessThanOrEqual(45);
    for (const [key, course] of entries) {
      expect(course.code).toBe(key);
      expect(course.code).toBe(`${course.subject} ${course.number}`);
      expect(course.code).toMatch(/^[A-Z]{3} \d{4}[A-Z]?$/);
      expect(course.title).not.toMatch(/^[( ]/);
      expect(["undergraduate", "graduate"]).toContain(course.level);
      if (course.creditsMax !== undefined) {
        expect(course.creditsMax).toBeGreaterThan(course.credits);
      }
    }
    expect(courses["STA 4906"]).toMatchObject({ credits: 1, creditsMax: 3 });
  });
});

describe("sample cross-file integrity", () => {
  it("references only known courses, terms, and instructors", async () => {
    const { courses, offerings, prereqs, programs, professors, meta } = await load();
    const known = new Set(Object.keys(courses));
    const terms = new Set(meta.termsCovered);
    const knownNames = new Set([
      ...Object.keys(professors),
      ...meta.parseReport.unmatchedProfessors,
    ]);

    for (const [code, offering] of Object.entries(offerings)) {
      expect(known.has(code)).toBe(true);
      for (const term of offering.terms) expect(terms.has(term)).toBe(true);
      for (const names of Object.values(offering.instructorsByTerm)) {
        for (const name of names) expect(knownNames.has(name)).toBe(true);
      }
    }
    for (const [code, tree] of Object.entries(prereqs)) {
      expect(known.has(code)).toBe(true);
      for (const dep of collectPrereqCodes(tree)) expect(known.has(dep)).toBe(true);
    }
    for (const program of programs) {
      for (const section of program.sections) {
        for (const rule of section.rules) {
          for (const code of rule.courses) expect(known.has(code)).toBe(true);
        }
      }
    }
    expect(meta.counts).toEqual({
      courses: known.size,
      offerings: Object.keys(offerings).length,
      prereqs: Object.keys(prereqs).length,
      programs: programs.length,
      professors: Object.keys(professors).length,
    });
  });

  it("marks MAA 4211 as fall-only", async () => {
    const { offerings } = await load();
    const offering = offerings["MAA 4211"];
    expect(offering.terms.length).toBeGreaterThan(0);
    for (const term of offering.terms) expect(term.endsWith("80")).toBe(true);
    expect(offering.seasons).toEqual({ fall: 2, spring: 0, summer: 0 });
  });
});

describe("sample programs, professors, prereqs", () => {
  it("has a valid Statistics BS and unique program ids", async () => {
    const { programs } = await load();
    const stats = programs.find((p) => p.id === "COAS-BSASTA");
    expect(stats?.type).toBe("major");
    expect(stats?.notes.some((n) => /minor/i.test(n))).toBe(true);
    expect(new Set(programs.map((p) => p.id)).size).toBe(programs.length);

    const rules: RequirementRule[] = programs.flatMap((p) =>
      p.sections.flatMap((s) => s.rules),
    );
    expect(new Set(rules.map((r) => r.type))).toEqual(new Set(["all", "select"]));
    for (const rule of rules) {
      if (rule.type !== "select") continue;
      expect(rule.count).toBeGreaterThanOrEqual(1);
      expect(rule.count).toBeLessThanOrEqual(rule.courses.length);
      expect(rule.label).not.toBe("");
    }
  });

  it("has professors including one without ratings", async () => {
    const { professors } = await load();
    const all = Object.values(professors);
    expect(all.length).toBeGreaterThanOrEqual(3);
    for (const p of all) expect(typeof p.legacyId).toBe("number");
    expect(all.some((p) => p.numRatings === 0 && p.avgRating === null)).toBe(true);
  });

  it("covers every prereq node kind", async () => {
    const { prereqs } = await load();
    const nodes = Object.values(prereqs).flatMap(flattenNodes);
    expect(nodes.some((n) => "and" in n)).toBe(true);
    expect(nodes.some((n) => "or" in n)).toBe(true);
    expect(nodes.some((n) => "raw" in n)).toBe(true);
    expect(nodes.some((n) => "course" in n && n.coreq === true)).toBe(true);
    expect(nodes.some((n) => "course" in n && n.minGrade !== undefined)).toBe(true);
  });
});

import LZString from "lz-string";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  MAX_HASH_LENGTH,
  MAX_JSON_BYTES,
  PLAN_FORMAT,
  buildShareUrl,
  decodePlanFromUrl,
  encodePlanToUrl,
  exportPlanJson,
  importPlanJson,
  planFileName,
  sanitizePlan,
} from "./planCodec";
import type { PlanImportResult } from "./planCodec";
import type { Plan } from "./types";

const fullPlan: Plan = {
  programIds: ["cs-bs", "math-minor"],
  startTerm: "202680",
  semesters: [
    { id: "202680", courses: ["COP 2220", "MAC 2311", "CHM 2045L"] },
    { id: "202710", courses: [] },
    { id: "202780", courses: ["COP 3530"] },
  ],
  completed: [
    { code: "ENC 1101", grade: "A", term: "202580" },
    { code: "MAC 1147", grade: null, term: null },
  ],
};
const emptyPlan: Plan = {
  programIds: [],
  startTerm: "202680",
  semesters: [],
  completed: [],
};

const compress = (value: unknown): string =>
  LZString.compressToEncodedURIComponent(
    typeof value === "string" ? value : JSON.stringify(value),
  );
const hashOf = (value: unknown, version = 1): string =>
  `#plan=${version}.${compress(value)}`;
const reasonOf = (result: PlanImportResult | null): string | undefined =>
  result && !result.ok ? result.error.reason : undefined;
const envelope = (overrides: Record<string, unknown> = {}): string =>
  JSON.stringify({
    format: PLAN_FORMAT,
    version: 1,
    exportedAt: "x",
    plan: fullPlan,
    ...overrides,
  });

afterEach(() => vi.restoreAllMocks());

describe("URL round trip", () => {
  it.each([
    ["empty plan", emptyPlan],
    ["full plan", fullPlan],
  ])("restores a %s", (_name, plan) => {
    expect(decodePlanFromUrl(encodePlanToUrl(plan))).toEqual({
      ok: true,
      plan,
    });
  });

  it("accepts a hash without the leading #", () => {
    expect(decodePlanFromUrl(encodePlanToUrl(fullPlan).slice(1))).toEqual({
      ok: true,
      plan: fullPlan,
    });
  });

  it("keeps the version outside the compressed part", () => {
    expect(encodePlanToUrl(fullPlan)).toMatch(/^#plan=1\./);
    expect(buildShareUrl(fullPlan, "https://x.test/plan")).toBe(
      `https://x.test/plan${encodePlanToUrl(fullPlan)}`,
    );
  });

  it("returns null when the hash carries no plan", () => {
    expect(decodePlanFromUrl("")).toBeNull();
    expect(decodePlanFromUrl("#other")).toBeNull();
  });

  it("reports an empty value", () => {
    expect(reasonOf(decodePlanFromUrl("#plan="))).toBe("empty");
  });
});

describe("URL errors", () => {
  it.each([
    ["garbage payload", "#plan=1.!!!not-lz!!!"],
    ["non-JSON text", hashOf("hello world")],
    ["missing separator", "#plan=abc"],
  ])("rejects %s", (_name, hash) => {
    expect(["corrupt", "unsupportedVersion"]).toContain(
      reasonOf(decodePlanFromUrl(hash)),
    );
  });

  it("treats non-JSON text as corrupt", () => {
    expect(reasonOf(decodePlanFromUrl(hashOf("{nope")))).toBe("corrupt");
  });

  it("treats a JSON array as not a plan", () => {
    expect(reasonOf(decodePlanFromUrl(hashOf([1, 2])))).toBe("notAPlan");
  });

  it("flags newer and unsupported versions before decompressing", () => {
    const spy = vi.spyOn(LZString, "decompressFromEncodedURIComponent");
    expect(reasonOf(decodePlanFromUrl("#plan=2.x"))).toBe("newerVersion");
    expect(reasonOf(decodePlanFromUrl("#plan=0.x"))).toBe("unsupportedVersion");
    expect(reasonOf(decodePlanFromUrl("#plan=a.x"))).toBe("unsupportedVersion");
    expect(spy).not.toHaveBeenCalled();
  });

  it("rejects an oversize hash without decompressing", () => {
    const spy = vi.spyOn(LZString, "decompressFromEncodedURIComponent");
    expect(
      reasonOf(decodePlanFromUrl(`#plan=1.${"a".repeat(MAX_HASH_LENGTH)}`)),
    ).toBe("tooLarge");
    expect(spy).not.toHaveBeenCalled();
  });

  it("rejects oversize decompressed JSON", () => {
    expect(
      reasonOf(decodePlanFromUrl(hashOf(`"${"a".repeat(MAX_JSON_BYTES)}"`))),
    ).toBe("tooLarge");
  });
});

describe("sanitizePlan", () => {
  it.each([
    ["missing field", { ...fullPlan, completed: undefined }],
    ["bad term", { ...fullPlan, startTerm: "202620" }],
    [
      "bad course code",
      { ...fullPlan, semesters: [{ id: "202680", courses: ["cop2220"] }] },
    ],
    [
      "bad completed code",
      { ...fullPlan, completed: [{ code: "x", grade: null, term: null }] },
    ],
    [
      "too many semesters",
      {
        ...fullPlan,
        semesters: Array.from({ length: 41 }, (_, i) => ({
          id: `${2000 + i}80`,
          courses: [],
        })),
      },
    ],
    [
      "too many courses in a semester",
      {
        ...fullPlan,
        semesters: [{ id: "202680", courses: Array(16).fill("COP 2220") }],
      },
    ],
    ["too many programs", { ...fullPlan, programIds: Array(11).fill("a") }],
    ["long string", { ...fullPlan, programIds: ["a".repeat(65)] }],
  ])("rejects %s", (_name, value) => {
    expect(sanitizePlan(value)).toBeNull();
    expect(reasonOf(decodePlanFromUrl(hashOf(value)))).toBe("notAPlan");
  });

  it("drops extra keys and __proto__", () => {
    const polluted = JSON.parse(
      '{"programIds":[],"startTerm":"202680","semesters":[{"id":"202680","courses":[],"x":1}],' +
        '"completed":[],"extra":true,"__proto__":{"admin":true}}',
    );
    const plan = sanitizePlan(polluted);
    expect(plan).toEqual({
      programIds: [],
      startTerm: "202680",
      semesters: [{ id: "202680", courses: [] }],
      completed: [],
    });
    expect(Object.keys(plan ?? {})).toEqual([
      "programIds",
      "startTerm",
      "semesters",
      "completed",
    ]);
  });

  it("does not deduplicate", () => {
    const duplicated = { ...fullPlan, programIds: ["a", "a"] };
    expect(sanitizePlan(duplicated)).toEqual(duplicated);
  });
});

describe("JSON", () => {
  it("round trips and records catalog year", () => {
    const text = exportPlanJson(fullPlan, {
      catalogYear: "2026-2027",
      now: new Date("2026-12-16T00:00:00Z"),
    });
    expect(JSON.parse(text)).toMatchObject({
      format: PLAN_FORMAT,
      version: 1,
      catalogYear: "2026-2027",
    });
    expect(importPlanJson(text)).toEqual({ ok: true, plan: fullPlan });
  });

  it("round trips an empty plan", () => {
    expect(importPlanJson(exportPlanJson(emptyPlan))).toEqual({
      ok: true,
      plan: emptyPlan,
    });
  });

  it("rejects bad envelopes", () => {
    expect(reasonOf(importPlanJson("not json"))).toBe("corrupt");
    expect(reasonOf(importPlanJson("[]"))).toBe("notAPlan");
    expect(reasonOf(importPlanJson(envelope({ format: "other" })))).toBe(
      "notAPlan",
    );
    expect(reasonOf(importPlanJson(envelope({ format: undefined })))).toBe(
      "notAPlan",
    );
    expect(
      reasonOf(importPlanJson(envelope({ plan: { programIds: [] } }))),
    ).toBe("notAPlan");
    expect(reasonOf(importPlanJson("x".repeat(MAX_JSON_BYTES + 1)))).toBe(
      "tooLarge",
    );
  });

  it("checks versions", () => {
    expect(reasonOf(importPlanJson(envelope({ version: 2 })))).toBe(
      "newerVersion",
    );
    expect(reasonOf(importPlanJson(envelope({ version: 0 })))).toBe(
      "unsupportedVersion",
    );
    expect(reasonOf(importPlanJson(envelope({ version: 1.5 })))).toBe(
      "unsupportedVersion",
    );
    expect(reasonOf(importPlanJson(envelope({ version: undefined })))).toBe(
      "unsupportedVersion",
    );
  });
});

describe("fuzz", () => {
  it("never throws on random strings", () => {
    const alphabet = '#plan=1.2&abcXYZ+-$ \n{}[]"\\\u0000é';
    let seed = 42;
    const next = (): number => (seed = (seed * 1103515245 + 12345) % 2 ** 31);
    for (let i = 0; i < 300; i += 1) {
      const text = Array.from(
        { length: next() % 60 },
        () => alphabet[next() % alphabet.length],
      ).join("");
      expect(() => decodePlanFromUrl(text)).not.toThrow();
      expect(() => decodePlanFromUrl(`#plan=1.${text}`)).not.toThrow();
      expect(() => importPlanJson(text)).not.toThrow();
    }
  });
});

describe("planFileName", () => {
  it("includes the date and extension", () => {
    expect(planFileName("json", new Date("2026-12-16T10:00:00Z"))).toBe(
      "unf4year-plan-2026-12-16.json",
    );
    expect(planFileName("pdf", new Date("2026-12-16T10:00:00Z"))).toBe(
      "unf4year-plan-2026-12-16.pdf",
    );
  });
});

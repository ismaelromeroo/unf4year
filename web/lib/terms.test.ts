import { describe, expect, it } from "vitest";
import { nextTermOfSeason, termLabel, termSeason } from "./terms";

describe("termSeason", () => {
  it("maps each suffix to its season", () => {
    expect(termSeason("202510")).toBe("spring");
    expect(termSeason("202550")).toBe("summer");
    expect(termSeason("202580")).toBe("fall");
  });

  it("returns null for an unknown suffix", () => {
    expect(termSeason("202520")).toBeNull();
    expect(termSeason("2025")).toBeNull();
  });
});

describe("nextTermOfSeason", () => {
  it("finds the next term of each season after fall 2025", () => {
    expect(nextTermOfSeason("202580", "spring")).toBe("202610");
    expect(nextTermOfSeason("202580", "summer")).toBe("202650");
    expect(nextTermOfSeason("202580", "fall")).toBe("202680");
  });

  it("finds a later term in the same year", () => {
    expect(nextTermOfSeason("202510", "fall")).toBe("202580");
  });

  it("returns the same term when inclusive", () => {
    expect(nextTermOfSeason("202580", "fall", true)).toBe("202580");
    expect(nextTermOfSeason("202580", "spring", true)).toBe("202610");
  });
});

describe("termLabel", () => {
  it("labels each season with its year", () => {
    expect(termLabel("202680")).toBe("Fall 2026");
    expect(termLabel("202710")).toBe("Spring 2027");
    expect(termLabel("202750")).toBe("Summer 2027");
  });

  it("returns the code for an unknown suffix", () => {
    expect(termLabel("202620")).toBe("202620");
  });
});

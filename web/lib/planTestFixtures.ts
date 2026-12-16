import type { Plan } from "./types";

/** Deterministic pseudo-random generator (32-bit LCG) returning values in [0, 2^16). */
export function seededRandom(seed: number): () => number {
  let state = seed >>> 0;
  return () => {
    state = (Math.imul(state, 1664525) + 1013904223) >>> 0;
    return state >>> 16;
  };
}

/** A plan at every import limit, with pseudo-random (poorly compressible) course codes. */
export function maxLimitsPlan(): Plan {
  const random = seededRandom(7);
  const letter = (): string => String.fromCharCode(65 + (random() % 26));
  const code = (): string =>
    `${letter()}${letter()}${letter()} ${1000 + (random() % 9000)}L`;
  return {
    programIds: Array.from({ length: 10 }, () =>
      Array.from({ length: 64 }, letter).join(""),
    ),
    startTerm: "202680",
    semesters: Array.from({ length: 40 }, (_, i) => ({
      id: `${2000 + i}80`,
      courses: Array.from({ length: 15 }, code),
    })),
    completed: Array.from({ length: 300 }, () => ({
      code: code(),
      grade: "B+",
      term: "202580",
    })),
  };
}

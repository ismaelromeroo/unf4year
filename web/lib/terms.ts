import type { Season, TermCode } from "./types";

const SEASON_SUFFIX: Record<Season, string> = {
  spring: "10",
  summer: "50",
  fall: "80",
};

/** Returns the season of a term code, or null when the suffix is not 10/50/80. */
export function termSeason(term: TermCode): Season | null {
  const suffix = term.slice(4);
  const match = (Object.keys(SEASON_SUFFIX) as Season[]).find(
    (season) => SEASON_SUFFIX[season] === suffix,
  );
  return match ?? null;
}

/**
 * First term of `season` strictly after `after` (or equal to it when `inclusive`).
 * Term codes are fixed-width, so string comparison orders them chronologically.
 */
export function nextTermOfSeason(
  after: TermCode,
  season: Season,
  inclusive = false,
): TermCode {
  const year = Number(after.slice(0, 4));
  const sameYear = `${year}${SEASON_SUFFIX[season]}`;
  const fits = inclusive ? sameYear >= after : sameYear > after;
  return fits ? sameYear : `${year + 1}${SEASON_SUFFIX[season]}`;
}

const SEASON_NAME: Record<Season, string> = {
  spring: "Spring",
  summer: "Summer",
  fall: "Fall",
};

/** Human label of a term code ("202680" -> "Fall 2026"); the code itself when unknown. */
export function termLabel(term: TermCode): string {
  const season = termSeason(term);
  return season ? `${SEASON_NAME[season]} ${term.slice(0, 4)}` : term;
}

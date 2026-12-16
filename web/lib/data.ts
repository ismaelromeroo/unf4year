import type {
  CoursesFile,
  Dataset,
  DatasetMeta,
  OfferingsFile,
  PrereqsFile,
  ProfessorsFile,
  ProgramsFile,
} from "./types";

/**
 * Typed loaders for public/data. The default reader uses fetch and so works only
 * in the browser; on the server inject `read` via LoadOptions.
 */
export type DataSource = "real" | "sample";
export type DataFile =
  | "courses"
  | "offerings"
  | "prereqs"
  | "programs"
  | "professors"
  | "meta";
/** Reads a JSON file relative to the data root and returns its parsed content. */
export type JsonReader = (relativePath: string) => Promise<unknown>;

export interface LoadOptions {
  source?: DataSource;
  read?: JsonReader;
}

/** The only meta.schemaVersion these loaders understand. */
export const SCHEMA_VERSION = 1;

const fetchCache = new Map<string, Promise<unknown>>();

/** Resolves the data source from NEXT_PUBLIC_DATA_SOURCE (unset means sample). */
export function defaultDataSource(): DataSource {
  const value = process.env.NEXT_PUBLIC_DATA_SOURCE;
  if (value === undefined || value === "") return "sample";
  if (value === "real" || value === "sample") return value;
  throw new Error(
    `Invalid NEXT_PUBLIC_DATA_SOURCE "${value}": expected "real" or "sample"`,
  );
}

/** Path of a data file relative to public/data. */
export function dataPath(file: DataFile, source: DataSource): string {
  return source === "sample" ? `sample/${file}.json` : `${file}.json`;
}

async function fetchJson(relativePath: string): Promise<unknown> {
  if (typeof window === "undefined") {
    throw new Error(
      "The default data reader is browser-only; pass a `read` function in LoadOptions on the server",
    );
  }
  const url = `/data/${relativePath}`;
  const response = await fetch(url);
  if (!response.ok) {
    throw new Error(`Failed to load ${url}: ${response.status} ${response.statusText}`);
  }
  return response.json();
}

/** Browser-only default reader: fetches from /data, caching one promise per path. */
function cachedFetchReader(relativePath: string): Promise<unknown> {
  let cached = fetchCache.get(relativePath);
  if (!cached) {
    cached = fetchJson(relativePath);
    fetchCache.set(relativePath, cached);
    const entry = cached;
    entry.catch(() => {
      if (fetchCache.get(relativePath) === entry) fetchCache.delete(relativePath);
    });
  }
  return cached;
}

async function loadFile<T>(file: DataFile, options: LoadOptions = {}): Promise<T> {
  const source = options.source ?? defaultDataSource();
  const read = options.read ?? cachedFetchReader;
  return (await read(dataPath(file, source))) as T;
}

export const loadCourses = (o?: LoadOptions) => loadFile<CoursesFile>("courses", o);
export const loadOfferings = (o?: LoadOptions) => loadFile<OfferingsFile>("offerings", o);
export const loadPrereqs = (o?: LoadOptions) => loadFile<PrereqsFile>("prereqs", o);
export const loadPrograms = (o?: LoadOptions) => loadFile<ProgramsFile>("programs", o);
export const loadProfessors = (o?: LoadOptions) => loadFile<ProfessorsFile>("professors", o);
/** Loads meta.json and rejects an unsupported schemaVersion. */
export async function loadMeta(options?: LoadOptions): Promise<DatasetMeta> {
  const meta = await loadFile<DatasetMeta>("meta", options);
  if (meta.schemaVersion !== SCHEMA_VERSION) {
    throw new Error(
      `Unsupported schemaVersion ${String(meta.schemaVersion)}: expected ${SCHEMA_VERSION}`,
    );
  }
  return meta;
}

/** Loads all six data files in parallel. */
export async function loadDataset(options?: LoadOptions): Promise<Dataset> {
  const [courses, offerings, prereqs, programs, professors, meta] = await Promise.all([
    loadCourses(options),
    loadOfferings(options),
    loadPrereqs(options),
    loadPrograms(options),
    loadProfessors(options),
    loadMeta(options),
  ]);
  return { courses, offerings, prereqs, programs, professors, meta };
}

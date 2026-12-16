import type {
  CoursesFile,
  Dataset,
  DatasetMeta,
  OfferingsFile,
  PrereqsFile,
  ProfessorsFile,
  ProgramsFile,
} from "./types";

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
  const url = `/data/${relativePath}`;
  const response = await fetch(url);
  if (!response.ok) {
    throw new Error(`Failed to load ${url}: ${response.status} ${response.statusText}`);
  }
  return response.json();
}

/** Default reader: fetches from /data, caching one promise per URL. */
function cachedFetchReader(relativePath: string): Promise<unknown> {
  let cached = fetchCache.get(relativePath);
  if (!cached) {
    cached = fetchJson(relativePath);
    fetchCache.set(relativePath, cached);
    cached.catch(() => fetchCache.delete(relativePath));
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
export const loadMeta = (o?: LoadOptions) => loadFile<DatasetMeta>("meta", o);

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

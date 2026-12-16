import type { PDFDict, PDFFont, PDFPage, PDFDocument, RGB } from "pdf-lib";
import {
  MAX_JSON_LENGTH,
  decodePlanFromUrl,
  encodePlanToUrl,
  exportPlanJson,
  importFailure,
  importPlanJson,
} from "./planCodec";
import type { PlanImportResult } from "./planCodec";
import { validatePlan } from "./planValidation";
import type { Warning } from "./planValidation";
import { termLabel } from "./terms";
import type { Course, CourseCode, Dataset, Plan, PrereqNode } from "./types";

/** The parts of the dataset the PDF reads. */
export type PdfData = Pick<
  Dataset,
  "courses" | "programs" | "prereqs" | "offerings" | "meta"
>;

type PdfLib = typeof import("pdf-lib");

const ATTACHMENT_NAME = "unf4year-plan.json";
const INFO_KEY = "UNF4YearPlan";
const MAX_PDF_BYTES = 5 * 1024 * 1024;
const MAX_ATTACHMENT_BYTES = 32 * 1024;
const MAX_NAME_TREE_DEPTH = 8;
const MAX_NAME_TREE_NODES = 256;
const MAX_FILE_SPECS = 64;

const PAGE_WIDTH = 612;
const PAGE_HEIGHT = 792;
const MARGIN = 54;
const CONTENT_WIDTH = PAGE_WIDTH - 2 * MARGIN;
const BODY_SIZE = 10;
const ROW_HEIGHT = 14;
const HEADING_HEIGHT = 18;
const CODE_COLUMN = 70;
const CREDITS_COLUMN = 50;
const FOOTER_Y = 30;
const MISSING_TITLE = "(not in catalog)";

interface Fonts {
  regular: PDFFont;
  bold: PDFFont;
  mono: PDFFont;
}

/** Page cursor that adds pages when content no longer fits. */
class PageWriter {
  page: PDFPage;
  y = PAGE_HEIGHT - MARGIN;

  constructor(
    private readonly doc: PDFDocument,
    private readonly fonts: Fonts,
    private readonly gray: RGB,
  ) {
    this.page = doc.addPage([PAGE_WIDTH, PAGE_HEIGHT]);
  }

  /** Moves to a new page when fewer than `height` points remain. */
  ensureSpace(height: number): void {
    if (this.y - height >= MARGIN) return;
    this.page = this.doc.addPage([PAGE_WIDTH, PAGE_HEIGHT]);
    this.y = PAGE_HEIGHT - MARGIN;
  }

  /** Draws one line at the cursor, then moves down by `height`. */
  line(
    text: string,
    options: {
      font?: PDFFont;
      size?: number;
      x?: number;
      height?: number;
      muted?: boolean;
    } = {},
  ): void {
    const {
      font = this.fonts.regular,
      size = BODY_SIZE,
      x = MARGIN,
      height = ROW_HEIGHT,
    } = options;
    this.ensureSpace(height);
    this.y -= height;
    this.page.drawText(safeText(text, font), {
      x,
      y: this.y + 3,
      size,
      font,
      color: options.muted ? this.gray : undefined,
    });
  }

  /** Draws a section heading, keeping it on the same page as the row after it. */
  heading(text: string): void {
    this.ensureSpace(HEADING_HEIGHT + ROW_HEIGHT);
    this.line(text, {
      font: this.fonts.bold,
      size: 12,
      height: HEADING_HEIGHT,
    });
  }

  /** Draws `text` right-aligned to `rightEdge` on the current line (after `line`). */
  rightAligned(text: string, rightEdge: number, font: PDFFont): void {
    const safe = safeText(text, font);
    this.page.drawText(safe, {
      x: rightEdge - font.widthOfTextAtSize(safe, BODY_SIZE),
      y: this.y + 3,
      size: BODY_SIZE,
      font,
    });
  }

  skip(height: number): void {
    this.y -= height;
  }
}

/** Replaces characters the standard fonts cannot encode with "?". */
function safeText(text: string, font: PDFFont): string {
  const supported = new Set(font.getCharacterSet());
  return Array.from(text.replace(/\s+/g, " "))
    .map((char) => (supported.has(char.codePointAt(0) ?? -1) ? char : "?"))
    .join("");
}

function truncateToWidth(
  text: string,
  font: PDFFont,
  size: number,
  maxWidth: number,
): string {
  const safe = safeText(text, font);
  if (font.widthOfTextAtSize(safe, size) <= maxWidth) return safe;
  let end = safe.length;
  while (
    end > 0 &&
    font.widthOfTextAtSize(`${safe.slice(0, end)}…`, size) > maxWidth
  )
    end -= 1;
  return `${safe.slice(0, end)}…`;
}

function wrapByWidth(
  text: string,
  font: PDFFont,
  size: number,
  maxWidth: number,
): string[] {
  const lines: string[] = [];
  let current = "";
  for (const char of safeText(text, font)) {
    if (font.widthOfTextAtSize(current + char, size) > maxWidth) {
      lines.push(current);
      current = "";
    }
    current += char;
  }
  return current ? [...lines, current] : lines;
}

function creditsLabel(course: Course | undefined): string {
  if (!course) return "0";
  return course.creditsMax
    ? `${course.credits}–${course.creditsMax}`
    : String(course.credits);
}

function creditsOf(courses: Dataset["courses"], codes: CourseCode[]): number {
  return codes.reduce((sum, code) => sum + (courses[code]?.credits ?? 0), 0);
}

function describePrereq(node: PrereqNode): string {
  if ("raw" in node) return node.raw;
  if ("course" in node) return node.course;
  if ("and" in node) return node.and.map(describePrereq).join(" and ");
  return `(${node.or.map(describePrereq).join(" or ")})`;
}

function warningText(warning: Warning): string {
  switch (warning.kind) {
    case "missingPrereq":
      return `missing prerequisite ${describePrereq(warning.unmet)}`;
    case "rawPrereq":
      return `prerequisite text needs a manual check: ${warning.text.join(" ")}`;
    case "offSeason":
      return `not offered in ${warning.season} (offered: ${warning.offeredSeasons.join(", ") || "unknown"})`;
    case "fillsUp":
      return `usually fills up (${Math.round(warning.avgFillRate * 100)}% full on average)`;
  }
}

function warningLines(plan: Plan, data: PdfData): string[] {
  const warnings = validatePlan(plan, data);
  return plan.semesters.flatMap(({ id, courses }) =>
    courses.flatMap((code) =>
      (warnings[id]?.[code] ?? []).map(
        (w) => `${code} (${termLabel(id)}): ${warningText(w)}`,
      ),
    ),
  );
}

function writeHeader(
  writer: PageWriter,
  fonts: Fonts,
  plan: Plan,
  data: PdfData,
  now: Date,
): void {
  writer.line("UNF 4-Year Plan", { font: fonts.bold, size: 20, height: 26 });
  for (const id of plan.programIds) {
    const program = data.programs.find((p) => p.id === id);
    writer.line(program ? `${program.name} (${program.type})` : id);
  }
  writer.line(`Start term: ${termLabel(plan.startTerm)}`);
  writer.line(`Catalog year: ${data.meta.catalogYear}`);
  writer.line(`Generated: ${now.toISOString().slice(0, 10)}`);
  if (data.meta.sample) {
    writer.line("Notice: built from sample data, not the real catalog.", {
      muted: true,
    });
  }
  writer.skip(8);
}

function writeCourseRow(
  writer: PageWriter,
  fonts: Fonts,
  code: CourseCode,
  data: PdfData,
): void {
  const course = data.courses[code];
  const titleX = MARGIN + CODE_COLUMN;
  const titleWidth = CONTENT_WIDTH - CODE_COLUMN - CREDITS_COLUMN;
  writer.line(code, { font: fonts.bold });
  writer.page.drawText(
    truncateToWidth(
      course?.title ?? MISSING_TITLE,
      fonts.regular,
      BODY_SIZE,
      titleWidth,
    ),
    { x: titleX, y: writer.y + 3, size: BODY_SIZE, font: fonts.regular },
  );
  writer.rightAligned(
    creditsLabel(course),
    MARGIN + CONTENT_WIDTH,
    fonts.regular,
  );
}

function writeSemesters(
  writer: PageWriter,
  fonts: Fonts,
  plan: Plan,
  data: PdfData,
): void {
  for (const { id, courses } of plan.semesters) {
    writer.heading(`${termLabel(id)} · ${creditsOf(data.courses, courses)} cr`);
    if (courses.length === 0)
      writer.line("No courses planned.", { muted: true });
    for (const code of courses) writeCourseRow(writer, fonts, code, data);
    writer.skip(8);
  }
}

function writeCompleted(writer: PageWriter, fonts: Fonts, plan: Plan): void {
  if (plan.completed.length === 0) return;
  writer.heading("Completed courses");
  for (const { code, grade, term } of plan.completed) {
    writer.line(code, { font: fonts.bold });
    writer.page.drawText(safeText(`Grade: ${grade ?? "-"}`, fonts.regular), {
      x: MARGIN + CODE_COLUMN,
      y: writer.y + 3,
      size: BODY_SIZE,
      font: fonts.regular,
    });
    writer.page.drawText(
      safeText(term ? termLabel(term) : "Term unknown", fonts.regular),
      {
        x: MARGIN + CODE_COLUMN + 100,
        y: writer.y + 3,
        size: BODY_SIZE,
        font: fonts.regular,
      },
    );
  }
  writer.skip(8);
}

function writeTotals(
  writer: PageWriter,
  fonts: Fonts,
  plan: Plan,
  data: PdfData,
): void {
  const planned = creditsOf(
    data.courses,
    plan.semesters.flatMap((s) => s.courses),
  );
  const completed = creditsOf(
    data.courses,
    plan.completed.map((c) => c.code),
  );
  writer.heading("Totals");
  writer.line(`Planned credits: ${planned}`);
  writer.line(`Completed credits: ${completed}`);
  writer.line(`Overall credits: ${planned + completed}`);
  writer.skip(8);
}

function writeWarnings(
  writer: PageWriter,
  fonts: Fonts,
  plan: Plan,
  data: PdfData,
): void {
  const lines = warningLines(plan, data);
  if (lines.length === 0) return;
  writer.heading("Warnings");
  for (const text of lines) {
    for (const row of wrapByWidth(
      text,
      fonts.regular,
      BODY_SIZE,
      CONTENT_WIDTH,
    )) {
      writer.line(row);
    }
  }
  writer.skip(8);
}

function writeShareUrl(
  writer: PageWriter,
  fonts: Fonts,
  shareUrl: string,
): void {
  writer.heading("Re-import this PDF or open the link");
  for (const text of wrapByWidth(shareUrl, fonts.mono, 8, CONTENT_WIDTH)) {
    writer.line(text, { font: fonts.mono, size: 8, height: 11 });
  }
}

function writeFooters(doc: PDFDocument, font: PDFFont): void {
  const pages = doc.getPages();
  pages.forEach((page, index) => {
    page.drawText(
      `Page ${index + 1} of ${pages.length} · Not official advising`,
      {
        x: MARGIN,
        y: FOOTER_Y,
        size: 8,
        font,
      },
    );
  });
}

/** Stores the share fragment in a custom Info key, the fallback when the attachment is lost. */
function setInfoPlan(lib: PdfLib, doc: PDFDocument, fragment: string): void {
  const { context } = doc;
  let info = context.lookupMaybe(context.trailerInfo.Info, lib.PDFDict);
  if (!info) {
    info = context.obj({});
    context.trailerInfo.Info = context.register(info);
  }
  info.set(lib.PDFName.of(INFO_KEY), lib.PDFString.of(fragment));
}

/** Renders the plan as a readable PDF that embeds the plan for re-import; rejects if pdf-lib cannot load. */
export async function exportPlanPdf(
  plan: Plan,
  data: PdfData,
  options: { shareUrl: string; now?: Date },
): Promise<Blob> {
  const lib = await import("pdf-lib");
  const now = options.now ?? new Date();
  const doc = await lib.PDFDocument.create({ updateMetadata: false });
  doc.setTitle("UNF 4-Year Plan");
  doc.setCreationDate(now);
  doc.setModificationDate(now);
  const fonts: Fonts = {
    regular: await doc.embedFont(lib.StandardFonts.Helvetica),
    bold: await doc.embedFont(lib.StandardFonts.HelveticaBold),
    mono: await doc.embedFont(lib.StandardFonts.Courier),
  };
  const writer = new PageWriter(doc, fonts, lib.rgb(0.4, 0.4, 0.4));
  writeHeader(writer, fonts, plan, data, now);
  writeSemesters(writer, fonts, plan, data);
  writeCompleted(writer, fonts, plan);
  writeTotals(writer, fonts, plan, data);
  writeWarnings(writer, fonts, plan, data);
  writeShareUrl(writer, fonts, options.shareUrl);
  writeFooters(doc, fonts.regular);
  await doc.attach(
    new TextEncoder().encode(
      exportPlanJson(plan, { catalogYear: data.meta.catalogYear, now }),
    ),
    ATTACHMENT_NAME,
    {
      mimeType: "application/json",
      description: "UNF 4-Year plan, re-import it on the plan page",
      creationDate: now,
      modificationDate: now,
    },
  );
  setInfoPlan(lib, doc, encodePlanToUrl(plan));
  const bytes = await doc.save();
  return new Blob([bytes as BlobPart], { type: "application/pdf" });
}

/** Looks up a value of one type, treating a missing or wrongly typed entry as absent. */
function lookupOrUndefined<T>(read: () => T | undefined): T | undefined {
  try {
    return read();
  } catch {
    return undefined;
  }
}

function fileSpecName(lib: PdfLib, spec: PDFDict): string | undefined {
  return lookupOrUndefined(() =>
    spec.context
      .lookupMaybe(
        spec.get(lib.PDFName.of("UF")) ?? spec.get(lib.PDFName.of("F")),
        lib.PDFString,
        lib.PDFHexString,
      )
      ?.decodeText(),
  );
}

/** File specs listed in the `Names` array of a name tree node; bad entries are skipped. */
function leafFileSpecs(lib: PdfLib, node: PDFDict): PDFDict[] {
  const names = lookupOrUndefined(() =>
    node.lookupMaybe(lib.PDFName.of("Names"), lib.PDFArray),
  );
  const specs: PDFDict[] = [];
  for (let i = 1; names && i < names.size(); i += 2) {
    const spec = lookupOrUndefined(() =>
      node.context.lookupMaybe(names.get(i), lib.PDFDict),
    );
    if (spec) specs.push(spec);
  }
  return specs;
}

/** Child nodes of a name tree node; bad entries are skipped. */
function childNodes(lib: PdfLib, node: PDFDict): PDFDict[] {
  const kids = lookupOrUndefined(() =>
    node.lookupMaybe(lib.PDFName.of("Kids"), lib.PDFArray),
  );
  const children: PDFDict[] = [];
  for (
    let i = 0;
    kids && i < Math.min(kids.size(), MAX_NAME_TREE_NODES);
    i += 1
  ) {
    const kid = lookupOrUndefined(() =>
      node.context.lookupMaybe(kids.get(i), lib.PDFDict),
    );
    if (kid) children.push(kid);
  }
  return children;
}

/**
 * Collects file specs of a name tree. Each node is visited once, and node count,
 * depth and spec count are all capped, so cyclic or fan-out trees stay cheap.
 */
function collectFileSpecs(lib: PdfLib, root: PDFDict): PDFDict[] {
  const specs: PDFDict[] = [];
  const visited = new Set<PDFDict>();
  const pending = [{ node: root, depth: 0 }];
  for (let next = pending.pop(); next; next = pending.pop()) {
    if (visited.has(next.node)) continue;
    if (visited.size >= MAX_NAME_TREE_NODES || specs.length >= MAX_FILE_SPECS)
      break;
    visited.add(next.node);
    specs.push(...leafFileSpecs(lib, next.node));
    if (next.depth < MAX_NAME_TREE_DEPTH) {
      pending.push(
        ...childNodes(lib, next.node).map((node) => ({
          node,
          depth: next.depth + 1,
        })),
      );
    }
  }
  return specs.slice(0, MAX_FILE_SPECS);
}

function readAttachedPlan(
  lib: PdfLib,
  doc: PDFDocument,
): PlanImportResult | null {
  const names = doc.catalog.lookupMaybe(lib.PDFName.of("Names"), lib.PDFDict);
  const tree = names?.lookupMaybe(lib.PDFName.of("EmbeddedFiles"), lib.PDFDict);
  if (!tree) return null;
  const spec = collectFileSpecs(lib, tree).find(
    (s) => fileSpecName(lib, s) === ATTACHMENT_NAME,
  );
  const embedded = lookupOrUndefined(() =>
    spec?.lookupMaybe(lib.PDFName.of("EF"), lib.PDFDict),
  );
  const stream = embedded?.context.lookup(embedded.get(lib.PDFName.of("F")));
  if (!(stream instanceof lib.PDFRawStream)) return null;
  if (stream.getContentsSize() > MAX_ATTACHMENT_BYTES)
    return importFailure("tooLarge");
  // Accepted risk: decoding inflates the stream fully before this size check, as does
  // PDFDocument.load for object streams; pdf-lib offers no cheap way to cap either.
  const bytes = lib.decodePDFRawStream(stream).decode();
  if (bytes.length > MAX_JSON_LENGTH) return importFailure("tooLarge");
  return importPlanJson(new TextDecoder().decode(bytes));
}

function readInfoPlan(lib: PdfLib, doc: PDFDocument): PlanImportResult | null {
  const info = doc.context.lookupMaybe(
    doc.context.trailerInfo.Info,
    lib.PDFDict,
  );
  const value = info?.lookupMaybe(
    lib.PDFName.of(INFO_KEY),
    lib.PDFString,
    lib.PDFHexString,
  );
  return value ? decodePlanFromUrl(value.decodeText()) : null;
}

/** Runs a reader, treating any structural failure as "nothing found". */
function attempt(read: () => PlanImportResult | null): PlanImportResult | null {
  try {
    return read();
  } catch {
    return null;
  }
}

async function toBytes(
  file: Blob | ArrayBuffer | Uint8Array,
): Promise<Uint8Array> {
  if (file instanceof Uint8Array) return file;
  return new Uint8Array(file instanceof Blob ? await file.arrayBuffer() : file);
}

/** Reads the plan back from a PDF made by {@link exportPlanPdf}; never throws. */
export async function importPlanFromPdf(
  file: Blob | ArrayBuffer | Uint8Array,
): Promise<PlanImportResult> {
  const size = file instanceof Blob ? file.size : file.byteLength;
  if (size > MAX_PDF_BYTES) return importFailure("tooLarge");
  let lib: PdfLib;
  let doc: PDFDocument;
  try {
    lib = await import("pdf-lib");
  } catch {
    return importFailure("pdfUnavailable");
  }
  try {
    doc = await lib.PDFDocument.load(await toBytes(file), {
      ignoreEncryption: true,
      updateMetadata: false,
      throwOnInvalidObject: false,
    });
  } catch {
    return importFailure("corrupt");
  }
  const results = [
    attempt(() => readAttachedPlan(lib, doc)),
    attempt(() => readInfoPlan(lib, doc)),
  ];
  return (
    results.find((r) => r?.ok) ??
    results.find((r) => r !== null) ??
    importFailure("noEmbeddedPlan")
  );
}

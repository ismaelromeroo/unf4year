import { readFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import { PDFDocument, PDFName } from "pdf-lib";
import { beforeAll, describe, expect, it } from "vitest";
import { loadDataset } from "./data";
import type { JsonReader } from "./data";
import { importFailure } from "./planCodec";
import { exportPlanPdf, importPlanFromPdf } from "./planPdf";
import type { PdfData } from "./planPdf";
import type { Plan } from "./types";

const dataRoot = fileURLToPath(new URL("../public/data/", import.meta.url));
const fsReader: JsonReader = async (relativePath) =>
  JSON.parse(await readFile(dataRoot + relativePath, "utf8"));

const NOW = new Date("2026-12-16T12:00:00Z");
const SHARE_URL = "https://unf4year.test/plan#plan=1.abc";

let data: PdfData;
let codes: string[];
beforeAll(async () => {
  const dataset = await loadDataset({ source: "sample", read: fsReader });
  data = dataset;
  codes = Object.keys(dataset.courses);
});

const plan = (semesterCount: number, extra: string[] = []): Plan => ({
  programIds: [],
  startTerm: "202680",
  semesters: Array.from({ length: semesterCount }, (_, i) => ({
    id: `${2026 + Math.floor((i + 1) / 2)}${i % 2 === 0 ? "80" : "10"}`,
    courses:
      i === 0 ? [...codes.slice(0, 5), ...extra] : codes.slice(5 + i, 8 + i),
  })),
  completed: [
    { code: codes[0], grade: "A", term: "202580" },
    { code: codes[1], grade: null, term: null },
  ],
});

const render = async (p: Plan): Promise<Uint8Array> =>
  new Uint8Array(
    await (
      await exportPlanPdf(p, data, { shareUrl: SHARE_URL, now: NOW })
    ).arrayBuffer(),
  );

async function stripped(
  bytes: Uint8Array,
  removeAttachment: boolean,
  removeInfo: boolean,
): Promise<Uint8Array> {
  const doc = await PDFDocument.load(bytes, { updateMetadata: false });
  if (removeAttachment) doc.catalog.delete(PDFName.of("Names"));
  if (removeInfo) {
    const info = doc.context.lookup(
      doc.context.trailerInfo.Info,
    ) as unknown as {
      delete: (name: PDFName) => boolean;
    };
    info.delete(PDFName.of("UNF4YearPlan"));
  }
  return doc.save();
}

const pageCount = async (bytes: Uint8Array): Promise<number> =>
  (await PDFDocument.load(bytes)).getPageCount();

describe("PDF round trip", () => {
  it("starts with %PDF and restores the plan", async () => {
    const p = plan(4);
    const bytes = await render(p);
    expect(new TextDecoder().decode(bytes.slice(0, 4))).toBe("%PDF");
    expect(await importPlanFromPdf(bytes)).toEqual({ ok: true, plan: p });
  });

  it("accepts Blob, ArrayBuffer and Uint8Array input", async () => {
    const p = plan(2);
    const blob = await exportPlanPdf(p, data, {
      shareUrl: SHARE_URL,
      now: NOW,
    });
    expect(await importPlanFromPdf(blob)).toEqual({ ok: true, plan: p });
    expect(await importPlanFromPdf(await blob.arrayBuffer())).toEqual({
      ok: true,
      plan: p,
    });
  });

  it("is deterministic for the same input", async () => {
    expect(await render(plan(2))).toEqual(await render(plan(2)));
  });

  it("uses more pages for a 12-semester plan", async () => {
    expect(await pageCount(await render(plan(12)))).toBeGreaterThan(
      await pageCount(await render(plan(1))),
    );
  });

  it("renders unknown courses and non-WinAnsi titles", async () => {
    const odd = plan(1, ["ZZZ 9999"]);
    const custom: PdfData = {
      ...data,
      courses: {
        ...data.courses,
        [codes[2]]: { ...data.courses[codes[2]], title: "Σ 数学 \u{1F600}" },
      },
    };
    const blob = await exportPlanPdf(odd, custom, {
      shareUrl: SHARE_URL,
      now: NOW,
    });
    expect(await importPlanFromPdf(blob)).toEqual({ ok: true, plan: odd });
  });
});

describe("PDF fallbacks and errors", () => {
  it("recovers from the Info key when the attachment is gone", async () => {
    const p = plan(3);
    const bytes = await stripped(await render(p), true, false);
    expect(await importPlanFromPdf(bytes)).toEqual({ ok: true, plan: p });
  });

  it("reports noEmbeddedPlan when both are gone", async () => {
    const bytes = await stripped(await render(plan(1)), true, true);
    expect(await importPlanFromPdf(bytes)).toEqual(
      importFailure("noEmbeddedPlan"),
    );
  });

  it("reports corrupt for random and truncated bytes", async () => {
    const random = new Uint8Array(2000).map((_, i) => (i * 7919) % 251);
    expect(await importPlanFromPdf(random)).toEqual(importFailure("corrupt"));
    const bytes = await render(plan(2));
    expect(
      await importPlanFromPdf(bytes.slice(0, Math.floor(bytes.length / 2))),
    ).toEqual(importFailure("corrupt"));
  });

  it("rejects files over 5 MB", async () => {
    expect(
      await importPlanFromPdf(new Uint8Array(5 * 1024 * 1024 + 1)),
    ).toEqual(importFailure("tooLarge"));
  });
});

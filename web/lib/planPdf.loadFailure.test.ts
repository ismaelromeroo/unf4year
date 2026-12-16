import { describe, expect, it, vi } from "vitest";
import { importFailure } from "./planCodec";
import { importPlanFromPdf } from "./planPdf";

vi.mock("pdf-lib", () => {
  throw new Error("chunk failed to load");
});

describe("importPlanFromPdf without pdf-lib", () => {
  it("returns a failure result instead of rejecting", async () => {
    expect(await importPlanFromPdf(new Uint8Array(10))).toEqual(
      importFailure("pdfUnavailable"),
    );
  });
});

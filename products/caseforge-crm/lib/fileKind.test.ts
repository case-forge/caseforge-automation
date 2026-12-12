import { describe, expect, it } from "vitest";
import { extensionOf, fileKind } from "./fileKind";

describe("fileKind", () => {
  it("colours the common kinds by extension, whatever the case", () => {
    expect(fileKind("WS.JIRASKOVA.docx")).toEqual({ label: "DOC", tone: "blue" });
    expect(fileKind("Letter.PDF")).toEqual({ label: "PDF", tone: "red" });
    expect(fileKind("Accounts.xlsx")).toEqual({ label: "XLS", tone: "green" });
    expect(fileKind("ID.jpeg")).toEqual({ label: "IMG", tone: "pink" });
    expect(fileKind("MJ - DOCS.zip")).toEqual({ label: "ZIP", tone: "violet" });
  });
  it("keeps pictures off the spreadsheet's green", () => {
    expect(fileKind("a.png").tone).not.toBe(fileKind("a.xlsx").tone);
  });
  it("shows an unknown extension as itself in grey, and none as FILE", () => {
    expect(fileKind("notes.txt")).toEqual({ label: "TXT", tone: "slate" });
    expect(fileKind("archive.backup")).toEqual({ label: "BACK", tone: "slate" });
    expect(fileKind("README")).toEqual({ label: "FILE", tone: "slate" });
    expect(fileKind(".hidden")).toEqual({ label: "FILE", tone: "slate" });
    expect(fileKind("trailing.")).toEqual({ label: "FILE", tone: "slate" });
  });
  it("takes the last extension of a name with dots in it", () => {
    expect(extensionOf("1[out]sent-loa.JIRASKOVA.pdf")).toBe("pdf");
  });
});

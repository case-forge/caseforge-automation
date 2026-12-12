
export type FileTone = "red" | "blue" | "green" | "orange" | "pink" | "violet" | "cyan" | "teal" | "slate";
export type FileKind = { label: string; tone: FileTone };

const GROUPS: ReadonlyArray<{ label: string; tone: FileTone; exts: readonly string[] }> = [
  { label: "PDF", tone: "red", exts: ["pdf"] },
  { label: "DOC", tone: "blue", exts: ["doc", "docx", "dot", "dotx", "rtf", "odt"] },
  { label: "XLS", tone: "green", exts: ["xls", "xlsx", "xlsm", "csv", "ods"] },
  { label: "PPT", tone: "orange", exts: ["ppt", "pptx", "odp"] },
  { label: "IMG", tone: "pink", exts: ["png", "jpg", "jpeg", "gif", "heic", "webp", "bmp", "tif", "tiff", "svg"] },
  { label: "ZIP", tone: "violet", exts: ["zip", "rar", "7z", "gz"] },
  { label: "EML", tone: "cyan", exts: ["eml", "msg"] },
  { label: "A/V", tone: "teal", exts: ["mp3", "wav", "m4a", "mp4", "mov", "avi", "mkv"] },
];

const BY_EXT = new Map(GROUPS.flatMap((g) => g.exts.map((e) => [e, { label: g.label, tone: g.tone }] as const)));

export function extensionOf(name: string): string {
  const dot = name.lastIndexOf(".");
  return dot > 0 && dot < name.length - 1 ? name.slice(dot + 1).toLowerCase() : "";
}

export function fileKind(name: string): FileKind {
  const ext = extensionOf(name);
  return BY_EXT.get(ext) ?? { label: ext ? ext.slice(0, 4).toUpperCase() : "FILE", tone: "slate" };
}

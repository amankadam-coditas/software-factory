import { api } from "./api";

/** Accepted by the "Load from file" buttons: text files, and PDFs (text read by the server). */
export const FILE_ACCEPT = ".md,.txt,.markdown,.pdf,text/plain,text/markdown,application/pdf";
const TEXT_MAX = 200_000;
const PDF_MAX = 10_000_000;

function toBase64(buf: ArrayBuffer): string {
  const bytes = new Uint8Array(buf);
  let bin = "";
  for (let i = 0; i < bytes.length; i += 0x8000) bin += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return btoa(bin);
}

/** The file's text. Throws with a message fit to show next to the box. */
export async function fileText(f: File): Promise<string> {
  const pdf = f.type === "application/pdf" || f.name.toLowerCase().endsWith(".pdf");
  if (!pdf) {
    if (f.size > TEXT_MAX) throw new Error("That file is over 200 KB. Paste the relevant part instead.");
    return f.text();
  }
  if (f.size > PDF_MAX) throw new Error("That PDF is over 10 MB. Paste the relevant part instead.");
  const r = await api("/api/extract-text", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name: f.name, data_base64: toBase64(await f.arrayBuffer()) }),
  });
  return (await r.json()).text as string;
}

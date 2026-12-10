import type { ReactNode } from "react";

/**
 * A small markdown renderer for the factory's own artifacts (spec, assumptions, repo map).
 * It builds React elements only, never HTML strings, so artifact text cannot inject markup.
 * Covers headings, paragraphs, lists (nested by indent), fenced code, block quotes, tables,
 * rules, and inline code, bold, italic and http(s) links.
 */

const SAFE_URL = /^https?:\/\//i;

function inline(text: string, key = "i"): ReactNode[] {
  const out: ReactNode[] = [];
  // code | link | bold | italic
  const re = /(`+)([^`]+?)\1|\[([^\]]+)\]\(([^)\s]+)\)|\*\*([^*]+)\*\*|__([^_]+)__|\*([^*\s][^*]*)\*|\b_([^_\s][^_]*)_\b/g;
  let last = 0, m: RegExpExecArray | null, n = 0;
  while ((m = re.exec(text))) {
    if (m.index > last) out.push(text.slice(last, m.index));
    const k = `${key}-${n++}`;
    if (m[2] != null) out.push(<code key={k} className="rounded bg-muted px-1 py-px font-mono text-[0.9em]">{m[2]}</code>);
    else if (m[3] != null) out.push(SAFE_URL.test(m[4])
      ? <a key={k} href={m[4]} target="_blank" rel="noreferrer noopener" className="text-brand underline underline-offset-2">{inline(m[3], k)}</a>
      : <span key={k}>{inline(m[3], k)}</span>);
    else if (m[5] != null || m[6] != null) out.push(<strong key={k} className="font-semibold">{inline(m[5] ?? m[6], k)}</strong>);
    else out.push(<em key={k}>{inline(m[7] ?? m[8], k)}</em>);
    last = re.lastIndex;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}

const H = ["text-title font-semibold", "text-title-sm font-semibold", "text-body font-semibold", "text-body font-semibold", "text-label font-semibold", "text-label font-semibold"];
const LIST = /^(\s*)([-*+]|\d+[.)])\s+(.*)$/;
const cells = (row: string) => row.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());

type Item = { indent: number; ordered: boolean; text: string };

function list(items: Item[], key: string): ReactNode {
  const base = items[0].indent;
  const groups: { item: Item; kids: Item[] }[] = [];
  for (const it of items) {
    if (it.indent > base && groups.length) groups[groups.length - 1].kids.push(it);
    else groups.push({ item: it, kids: [] });
  }
  const Tag = items[0].ordered ? "ol" : "ul";
  return (
    <Tag key={key} className={`flex flex-col gap-1 pl-5 ${items[0].ordered ? "list-decimal" : "list-disc"} marker:text-muted-foreground`}>
      {groups.map((g, i) => {
        const task = /^\[([ xX])\]\s+(.*)$/.exec(g.item.text);
        return (
          <li key={i}>
            {task ? <><input type="checkbox" checked={task[1] !== " "} readOnly disabled className="mr-1.5 align-middle" />{inline(task[2], `${key}-${i}`)}</> : inline(g.item.text, `${key}-${i}`)}
            {g.kids.length > 0 && <div className="mt-1">{list(g.kids, `${key}-${i}-k`)}</div>}
          </li>
        );
      })}
    </Tag>
  );
}

export function Markdown({ text }: { text: string }) {
  const lines = text.replace(/\r\n?/g, "\n").split("\n");
  const blocks: ReactNode[] = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i], k = `b${i}`;
    if (!line.trim()) { i++; continue; }
    const fence = /^\s*(```|~~~)(.*)$/.exec(line);
    if (fence) {
      const body: string[] = [];
      for (i++; i < lines.length && !lines[i].trim().startsWith(fence[1]); i++) body.push(lines[i]);
      i++;
      blocks.push(<pre key={k} className="scrollbar-slim overflow-x-auto rounded-lg bg-muted px-3 py-2.5 font-mono text-caption/5">{body.join("\n")}</pre>);
      continue;
    }
    const h = /^(#{1,6})\s+(.*?)\s*#*\s*$/.exec(line);
    if (h) {
      const lvl = h[1].length, Tag = `h${Math.min(lvl + 1, 6)}` as "h2";
      blocks.push(<Tag key={k} className={`${H[lvl - 1]} ${lvl <= 2 ? "mt-2" : "mt-1"} tracking-tight`}>{inline(h[2], k)}</Tag>);
      i++; continue;
    }
    if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(line)) { blocks.push(<hr key={k} className="border-border" />); i++; continue; }
    if (/^\s*\|.*\|\s*$/.test(line) && i + 1 < lines.length && /^\s*\|?[\s:|-]+\|?\s*$/.test(lines[i + 1]) && lines[i + 1].includes("-")) {
      const head = cells(line), rows: string[][] = [];
      for (i += 2; i < lines.length && /^\s*\|.*\|\s*$/.test(lines[i]); i++) rows.push(cells(lines[i]));
      blocks.push(
        <div key={k} className="scrollbar-slim overflow-x-auto rounded-lg border border-border">
          <table className="w-full text-left text-label">
            <thead className="bg-muted/60"><tr>{head.map((c, j) => <th key={j} className="px-3 py-1.5 font-medium">{inline(c, `${k}h${j}`)}</th>)}</tr></thead>
            <tbody className="divide-y divide-border">{rows.map((r, ri) => <tr key={ri}>{r.map((c, j) => <td key={j} className="px-3 py-1.5 align-top">{inline(c, `${k}r${ri}c${j}`)}</td>)}</tr>)}</tbody>
          </table>
        </div>);
      continue;
    }
    if (/^\s*>/.test(line)) {
      const body: string[] = [];
      for (; i < lines.length && /^\s*>/.test(lines[i]); i++) body.push(lines[i].replace(/^\s*>\s?/, ""));
      blocks.push(<blockquote key={k} className="border-l-2 border-border pl-3 text-muted-foreground"><Markdown text={body.join("\n")} /></blockquote>);
      continue;
    }
    if (LIST.test(line)) {
      const items: Item[] = [];
      for (; i < lines.length; i++) {
        const m = LIST.exec(lines[i]);
        if (m) { items.push({ indent: m[1].replace(/\t/g, "  ").length, ordered: /\d/.test(m[2]), text: m[3] }); continue; }
        if (lines[i].trim() && /^\s{2,}/.test(lines[i]) && items.length) { items[items.length - 1].text += " " + lines[i].trim(); continue; }
        break;
      }
      blocks.push(list(items, k));
      continue;
    }
    const para: string[] = [line.trim()];   // always consume at least this line
    for (i++; i < lines.length && lines[i].trim() && !/^\s*(#{1,6}\s|```|~~~|>|\|)/.test(lines[i]) && !LIST.test(lines[i]); i++) para.push(lines[i].trim());
    blocks.push(<p key={k} className="text-body/relaxed">{inline(para.join(" "), k)}</p>);
  }
  return <div className="flex max-w-3xl flex-col gap-3 break-words">{blocks}</div>;
}

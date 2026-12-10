import { useEffect, useState } from "react";
import { ChevronRight, CornerLeftUp, Folder, FolderGit2, HardDrive, Loader2 } from "lucide-react";
import { Skeleton } from "@/components/ui/skeleton";
import { browseFolder } from "@/lib/api";
import type { FsListing } from "@/lib/types";
import { cn } from "@/lib/cn";

/** Server-side folder picker: a browser can't read local paths, so the (localhost) server lists folders. */
export function FolderBrowser({ start, onPick, onNavigate }: {
  start?: string; onPick: (path: string, isGit: boolean) => void; onNavigate?: (listing: FsListing) => void;
}) {
  const [listing, setListing] = useState<FsListing | null>(null);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(true);

  const go = async (path?: string) => {
    setBusy(true); setErr("");
    try { const l = await browseFolder(path); setListing(l); onNavigate?.(l); }
    catch (e) { setErr((e as Error).message); }
    setBusy(false);
  };
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => { void go(start || undefined); }, []);

  const crumbs = listing?.path ? listing.path.split(/[\\/]/).filter(Boolean) : [];
  const crumbPath = (i: number) => {
    const sep = listing!.path.includes("\\") ? "\\" : "/";
    const joined = crumbs.slice(0, i + 1).join(sep);
    return sep === "\\" ? (i === 0 ? joined + "\\" : joined) : "/" + joined;
  };

  return (
    <div className="flex flex-col overflow-hidden rounded-lg border border-input">
      <div className="flex h-8 items-center gap-0.5 overflow-x-auto border-b border-border bg-muted/50 px-1.5 text-caption whitespace-nowrap">
        <button type="button" onClick={() => go("")} aria-label="Drives" className="rounded-sm p-1 text-muted-foreground hover:bg-surface-selected hover:text-foreground"><HardDrive className="size-3.5" /></button>
        {crumbs.map((c, i) => (
          <span key={i} className="flex items-center">
            <ChevronRight className="size-3 text-faint-foreground" />
            <button type="button" onClick={() => go(crumbPath(i))} className={cn("rounded-sm px-1 py-0.5 hover:bg-surface-selected", i === crumbs.length - 1 ? "font-medium text-foreground" : "text-muted-foreground")}>{c}</button>
          </span>
        ))}
        {busy && <Loader2 className="ml-auto size-3.5 shrink-0 animate-spin text-muted-foreground" />}
      </div>
      <ul className="scrollbar-slim h-56 overflow-y-auto p-1" aria-label="Folders">
        {!listing && busy && [0, 1, 2, 3].map((i) => <li key={i} className="p-1"><Skeleton className="h-6 w-full" /></li>)}
        {err && <li className="p-2 text-label text-destructive" role="alert">{err}</li>}
        {listing?.parent != null && (
          <li><button type="button" onClick={() => go(listing.parent!)} className="flex h-8 w-full items-center gap-2 rounded-menu-item px-2 text-body text-muted-foreground transition-colors hover:bg-surface-hover"><CornerLeftUp className="size-4" />Up one level</button></li>
        )}
        {listing?.entries.map((e) => (
          <li key={e.path}>
            <button type="button" onClick={() => go(e.path)} onDoubleClick={() => e.is_git && onPick(e.path, true)}
              className="group flex h-8 w-full items-center gap-2 rounded-menu-item px-2 text-left text-body transition-colors hover:bg-surface-hover focus-visible:outline-2 focus-visible:outline-ring">
              {e.is_git ? <FolderGit2 className="size-4 shrink-0 text-brand" /> : <Folder className="size-4 shrink-0 text-muted-foreground" />}
              <span className="min-w-0 flex-1 truncate">{e.name}</span>
              {e.is_git && <span className="text-micro text-brand">Git repo</span>}
              <ChevronRight className="size-3.5 shrink-0 text-faint-foreground opacity-0 group-hover:opacity-100" />
            </button>
          </li>
        ))}
        {listing && !busy && listing.entries.length === 0 && !err && <li className="p-3 text-center text-label text-muted-foreground">No sub-folders</li>}
      </ul>
    </div>
  );
}

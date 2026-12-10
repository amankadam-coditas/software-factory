import { createContext, useContext } from "react";
import { ExternalLink } from "lucide-react";
import { cn } from "./cn";

/** Web URL of a git remote (GitHub, GitLab, Bitbucket, Azure DevOps or any https host), or null. */
export function remoteWebUrl(remote: string | null | undefined): string | null {
  if (!remote) return null;
  let r = remote.trim();
  const scp = /^[\w.-]+@([^:/]+):(.+)$/.exec(r);                       // git@github.com:o/r.git
  if (scp) r = `https://${scp[1]}/${scp[2]}`;
  else if (r.startsWith("ssh://")) r = r.replace(/^ssh:\/\/(?:[^@/]+@)?([^/:]+)(?::\d+)?\//, "https://$1/");
  else if (r.startsWith("http://")) r = r.replace(/^http:/, "https:");
  if (!r.startsWith("https://")) return null;                          // local path or file:// remote
  try {
    const u = new URL(r);
    u.username = ""; u.password = "";                                  // never leak a token from the remote URL
    if (u.hostname === "ssh.dev.azure.com") {                          // ssh.dev.azure.com/v3/org/proj/repo
      const [, , org, proj, repo] = u.pathname.split("/");
      return `https://dev.azure.com/${org}/${proj}/_git/${repo}`;
    }
    return (u.origin + u.pathname).replace(/\.git\/?$/, "").replace(/\/$/, "");
  } catch { return null; }
}

export function commitUrl(web: string | null, sha: string): string | null {
  if (!web || !/^[0-9a-f]{7,40}$/i.test(sha)) return null;
  const host = new URL(web).hostname;
  if (host.includes("gitlab")) return `${web}/-/commit/${sha}`;
  if (host.includes("bitbucket")) return `${web}/commits/${sha}`;
  return `${web}/commit/${sha}`;                                       // GitHub, Gitea, Azure DevOps
}

export const RemoteContext = createContext<string | null>(null);

/** A short commit SHA, linked to the commit on the remote when the remote has a web page. */
export function Sha({ sha, len = 7, pushed = true, className }: { sha: string; len?: number; pushed?: boolean; className?: string }) {
  const web = useContext(RemoteContext);
  const url = pushed ? commitUrl(web, sha) : null;                    // an unpushed commit has no page yet
  const text = sha.slice(0, len);
  if (!url) return <span className={cn("font-mono", className)} title={sha}>{text}</span>;
  return (
    <a href={url} target="_blank" rel="noreferrer noopener" title={`Open ${sha.slice(0, 10)} on the remote`} onClick={(e) => e.stopPropagation()}
      className={cn("inline-flex items-center gap-0.5 rounded-sm font-mono underline-offset-2 outline-none hover:text-foreground hover:underline focus-visible:outline-2 focus-visible:outline-solid focus-visible:outline-ring", className)}>
      {text}<ExternalLink className="size-3 opacity-60" />
    </a>
  );
}

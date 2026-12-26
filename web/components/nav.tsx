"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useRef, useState } from "react";

import { type PaperStatus, api, useApi } from "@/lib/api";

const LINKS = [
  ["/", "Chart"],
  ["/leaderboard/", "Leaderboard"],
  ["/runs/", "Runs"],
  ["/sweeps/", "Sweeps"],
  ["/walkforward/", "Walk-forward"],
  ["/paper/", "Paper trading"],
  ["/data/", "Data"],
  ["/alerts/", "Alerts"],
] as const;

function isActive(href: string, path: string) {
  const norm = path.endsWith("/") ? path : path + "/";
  if (href === "/") return norm === "/";
  if (href === "/leaderboard/") return norm.startsWith(href) || norm.startsWith("/version/");
  if (href === "/runs/") return norm.startsWith(href) || norm.startsWith("/run/");
  if (href === "/sweeps/") return norm.startsWith(href) || norm.startsWith("/sweep/");
  return norm.startsWith(href);
}

export function Nav() {
  const path = usePathname() || "/";
  const menu = useRef<HTMLDetailsElement>(null);
  useEffect(() => {
    if (menu.current) menu.current.open = false;
  }, [path]);
  const links = LINKS.map(([href, label]) => (
    <Link key={href} href={href} className={isActive(href, path) ? "active" : ""}>
      {label}
    </Link>
  ));
  const current = LINKS.find(([href]) => isActive(href, path))?.[1] ?? "Menu";
  return (
    <>
      <nav className="nav nav-wide">{links}</nav>
      <details className="nav-menu" ref={menu}>
        <summary>{current} ▾</summary>
        <nav className="nav-drop">{links}</nav>
      </details>
    </>
  );
}

/** Always-visible kill switch: same as `incubator kill`. */
export function KillSwitch() {
  const s = useApi<PaperStatus>("/api/paper/status", 5000);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const runner = s.data?.runner ?? null;
  const pending = s.data?.kill_pending ?? null;
  const kill = async () => {
    if (!window.confirm("Kill switch: cancel every incubator order, close every incubator position on the demo account, and stop the paper runner?")) return;
    setBusy(true);
    try {
      await api("/api/kill", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ reason: "dashboard kill button" }) });
      setMsg("kill requested");
      s.reload();
    } catch (e) {
      setMsg((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="killsw">
      <span className={`runner-dot ${runner ? "on" : ""}`} title={runner ? `Paper runner running (pid ${runner.pid})` : "No paper runner is running"}>
        {runner ? "● runner on" : "○ runner off"}
      </span>
      <button className="danger" onClick={kill} disabled={busy || !runner || !!pending} title={runner ? "Cancel all incubator orders, close all incubator positions, stop the runner" : "No runner to stop. With the runner off, use `incubator kill` in a terminal."}>
        ⛔ Kill
      </button>
      {pending && <b className="neg">kill pending</b>}
      {msg && !pending && <span className="muted">{msg}</span>}
    </div>
  );
}

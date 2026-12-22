"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

const LINKS = [
  ["/", "Leaderboard"],
  ["/runs/", "Runs"],
  ["/sweeps/", "Sweeps"],
  ["/walkforward/", "Walk-forward"],
  ["/paper/", "Paper trading"],
  ["/data/", "Data"],
  ["/alerts/", "Alerts"],
] as const;

export function Nav() {
  const path = usePathname() || "/";
  const norm = path.endsWith("/") ? path : path + "/";
  const active = (href: string) =>
    href === "/" ? norm === "/" || norm.startsWith("/version/") : norm.startsWith(href) || (href === "/runs/" && norm.startsWith("/run/")) || (href === "/sweeps/" && norm.startsWith("/sweep/"));
  return (
    <nav className="nav">
      {LINKS.map(([href, label]) => (
        <Link key={href} href={href} className={active(href) ? "active" : ""}>
          {label}
        </Link>
      ))}
    </nav>
  );
}

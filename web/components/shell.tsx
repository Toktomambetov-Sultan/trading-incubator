"use client";

import { usePathname } from "next/navigation";
import type { ReactNode } from "react";

/** The chart workspace fills the window; other pages keep the reading width. */
export function Main({ children }: { children: ReactNode }) {
  const path = usePathname() || "/";
  return <main className={path === "/" ? "full" : ""}>{children}</main>;
}

import type { Metadata } from "next";
import type { ReactNode } from "react";

import { KillSwitch, Nav } from "@/components/nav";
import { Main } from "@/components/shell";

import "./globals.css";

export const metadata: Metadata = { title: "Incubator", description: "Trading algorithm incubator dashboard" };

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en">
      <body>
        <header className="topbar">
          <span className="brand">Incubator</span>
          <Nav />
          <span className="env badge">demo only · live disabled</span>
          <KillSwitch />
        </header>
        <Main>{children}</Main>
      </body>
    </html>
  );
}

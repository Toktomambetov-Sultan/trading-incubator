"use client";

import { useSearchParams } from "next/navigation";
import { Suspense } from "react";

import { VersionReport } from "@/components/version-report";

function VersionPage() {
  const id = useSearchParams().get("id");
  if (!id) return <div className="error">No candidate id in the address (?id=…).</div>;
  return <VersionReport id={id} />;
}

export default function Page() {
  return (
    <Suspense fallback={<div className="muted">Loading…</div>}>
      <VersionPage />
    </Suspense>
  );
}

"use client";

import { useSearchParams } from "next/navigation";
import { Suspense } from "react";

import { RunView } from "@/components/run-view";

function RunPage() {
  const id = useSearchParams().get("id");
  if (!id) return <div className="error">No run id in the address (?id=…).</div>;
  return <RunView runId={id} />;
}

export default function Page() {
  return (
    <Suspense fallback={<div className="muted">Loading…</div>}>
      <RunPage />
    </Suspense>
  );
}

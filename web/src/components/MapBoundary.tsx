"use client";

import { catchError } from "next/error";

import { useT } from "@/lib/i18n";

// MapLibre throws when the browser has no WebGL (old machines, remote desktops, company
// policies). Without a boundary that error would take the whole page down, list included.
function MapFailed() {
  const t = useT();
  return (
    <p
      role="status"
      className="flex h-40 items-center justify-center rounded-lg border border-line bg-subtle p-6 text-center text-sm text-muted"
    >
      {t.t("mapFailed")}
    </p>
  );
}

export default catchError(MapFailed);

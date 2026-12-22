import type { NextConfig } from "next";

// Static export: `npm run build` writes web/out, which `incubator dashboard`
// serves. Pages read ids from the query string (?id=...), so no server is needed.
const config: NextConfig = {
  output: "export",
  trailingSlash: true,
  images: { unoptimized: true },
  reactStrictMode: true,
};

export default config;

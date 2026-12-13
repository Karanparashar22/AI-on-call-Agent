import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  // Static export: `next build` writes plain HTML/CSS/JS to `out/` (Render static site).
  output: "export",
  turbopack: {
    rules: {
      // Tailwind CSS v4 runs as a Turbopack loader. Without this rule `@import "tailwindcss"`
      // is never expanded and no utility classes are generated - the page renders unstyled.
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
};

export default nextConfig;

import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import react from "@vitejs/plugin-react";
import { configDefaults, defineConfig } from "vitest/config";

export default defineConfig({
  plugins: [
    react(),
    {
      name: "operator-license",
      generateBundle(_, bundle) {
        const entry = bundle["operator.js"];
        if (entry?.type === "chunk") {
          const license = readFileSync(new URL("./node_modules/react/LICENSE", import.meta.url), "utf8");
          entry.code = `/*!\n${license.trim()}\n*/\n${entry.code}`;
        }
      },
    },
  ],
  publicDir: "../ternguard/static",
  server: {
    fs: {
      allow: [
        fileURLToPath(new URL(".", import.meta.url)),
        fileURLToPath(new URL("../tests/fixtures/operator_views", import.meta.url)),
        fileURLToPath(new URL("../ternguard/static/datetime.js", import.meta.url)),
      ],
    },
  },
  build: {
    outDir: "../ternguard/static/operator",
    emptyOutDir: true,
    target: "es2022",
    sourcemap: false,
    manifest: false,
    copyPublicDir: false,
    rollupOptions: {
      input: "src/main.tsx",
      output: {
        entryFileNames: "operator.js",
        chunkFileNames: "[name].js",
        assetFileNames: "[name][extname]",
        inlineDynamicImports: true,
      },
    },
  },
  test: {
    exclude: [...configDefaults.exclude, "tests/**/*.spec.ts"],
  },
});

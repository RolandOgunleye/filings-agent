import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [react()],
  build: { outDir: "../app/static", emptyOutDir: true }, // FastAPI serves this folder
  server: { proxy: { "/research": "http://localhost:8000", "/jobs": "http://localhost:8000" } },
});

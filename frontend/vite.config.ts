import { defineConfig } from "vite";
import vue from "@vitejs/plugin-vue";

// Dev server (npm run dev) forwards the API to the running job-agent backend.
export default defineConfig({
  plugins: [vue()],
  server: { host: "127.0.0.1", proxy: { "/api": "http://127.0.0.1:8000" } },
});

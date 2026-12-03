import react from '@vitejs/plugin-react';
import { defineConfig } from 'vite';

// The built page is served by the Python app at /app/. `npm run dev` proxies to a running app.
const app = 'http://localhost:8000';

export default defineConfig({
  plugins: [react()],
  base: '/app/',
  build: { outDir: '../vision/web/app', emptyOutDir: true },
  server: { proxy: { '/api': app, '/stream.mjpg': app, '/evidence': app } },
});

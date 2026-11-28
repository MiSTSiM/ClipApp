import { defineConfig } from 'vite';
import { svelte } from '@sveltejs/vite-plugin-svelte';

// In dev, run the FastAPI backend on :7860 and `npm run dev` here on :5173.
// The proxy makes /api and /media same-origin, so no CORS surprises.
export default defineConfig({
  plugins: [svelte()],
  server: {
    port: 5173,
    proxy: {
      '/api': 'http://127.0.0.1:7860',
      '/media': 'http://127.0.0.1:7860'
    }
  },
  build: {
    outDir: 'dist',
    emptyOutDir: true
  }
});

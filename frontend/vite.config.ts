import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// Dev: `npm run dev` proxies /api to the Python server (python -m erecruit_hub serve).
// Prod: `npm run build` -> dist/, which the Python server serves itself.
// The proxy means the frontend always calls relative /api/... URLs: same origin in both dev and prod,
// so no CORS setup and no hard-coded backend host in the app code.
export default defineConfig({
  plugins: [react(), tailwindcss()],
  // 8765 is the Python server's port; it listens on 127.0.0.1 only (local app, not exposed to the network).
  server: { port: 5173, proxy: { '/api': 'http://127.0.0.1:8765' } },
})

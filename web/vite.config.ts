import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// In development (npm run dev) the API calls go through Vite to the API on :8100, so the app and the API share an
// origin, exactly as they do when the API serves the built app.
const api = 'http://127.0.0.1:8100'
export default defineConfig({
  plugins: [react()],
  server: {
    proxy: Object.fromEntries(
      ['/tickets', '/approvals', '/actions', '/patterns', '/metrics', '/health', '/demo'].map((p) => [p, api]),
    ),
  },
})

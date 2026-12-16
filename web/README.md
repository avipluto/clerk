# Clerk app

The React app for Clerk: inbox with live runs, the approval queue, pattern review and metrics. It talks only to the
Clerk API. See the [main README](../README.md#the-app-m7).

```bash
npm install
npm run dev      # http://localhost:5173, with API calls proxied to the API on :8100 (docker compose up)
npm run build    # web/dist; the API serves it at http://localhost:8100 (the Docker image builds it for you)
```

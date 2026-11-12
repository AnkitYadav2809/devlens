# DevLens frontend

React + TypeScript, built with Vite.

```bash
npm install
npm run dev      # http://localhost:5173 — proxies /api to http://127.0.0.1:8000
npm run build    # type-checks, then builds to dist/
```

Set `DEVLENS_API_URL` to proxy to a different backend.

Screens: sign in / register, projects, and per project: Debug (ask a question, see
evidence-backed findings), Import (upload, review the redacted preview, confirm or discard),
Knowledge (imported documents), History (past runs) and Members.

The access token is kept in `sessionStorage`, so it survives a reload but not closing the tab.

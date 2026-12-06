# ADR 0013: Vite single-page apps, not Next.js

- Status: accepted
- Date: 2026-12-06

## Context

There are two frontends: Quill (library, document viewer, streamed chat) and the Triage command
center (live investigation view, replays, evaluation dashboard). Both sit behind a login, need no
SEO, and talk to a Python API. Everything runs in one 512 MB Render service.

## Decision

1. **Vite + React + TypeScript single-page apps**, built to static files and served by the same
   FastAPI process that serves the APIs (`/` for Triage, `/quill` for Quill).
2. **TanStack Router and TanStack Query** for typed routes and server state; types generated from
   the OpenAPI documents (`make openapi`).
3. **No server-side rendering.** Live data arrives over SSE from the API.

## Consequences

- No Node.js process in production, so memory goes to the Python app. The frontends and the API
  share one origin, which keeps cookies simple and removes CORS.
- First load downloads the app bundle. Hashed assets are cached for a year and responses are
  gzipped; Lighthouse performance and accessibility stay at or above 90 (`make lighthouse`).
- Pages are not indexable by search engines, which these internal tools do not need.

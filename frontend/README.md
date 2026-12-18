# CEHO browser

Sign in, create or join a session, send one microphone, or read Delibero topics.

## Development

Start the hot server, then from `frontend/`:

```bash
npm install
npm run dev
```

Vite serves the page and proxies `POST /login`, `POST /sessions`, and `GET /health` to `http://127.0.0.1:8000`. Set `CEHO_DEV_PROXY` to point that proxy at a hot server on another address. A refresh of `/login` or `/sessions/:id` stays on the page.

## Delibero Topics

Open `/delibero/demo` after `npm run dev` to try the [sample reader](../docs/functional/guides/delibero-topics.md) without a backend. The first sentence includes a synthetic audio clip.

The live route at `/delibero` requires [Delibero HTTP endpoints](https://github.com/ArindamRoy23/ceho/issues/107), still pending. Vite forwards `/api/delibero/` to `http://127.0.0.1:8001`. Set `DELIBERO_DEV_PROXY` to use another Delibero address. The existing hot server proxy is separate.

## Production

`npm run build` writes `dist/`. Serve those files on the hot server's HTTPS origin. Forward `/api/delibero/` to Delibero with the path and Authorization header intact. Forward `POST /login` and `POST /sessions` to the hot server, and serve `index.html` for the page paths.

## Checks

```bash
npm test
npm run typecheck
npm run lint
```

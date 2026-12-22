# gomoku-web

The browser game: React 19 + Vite 8 + TypeScript + Tailwind CSS 4. It keeps
the game state itself and asks the API (`POST /api/v1/move`) for engine
moves. Architecture and decisions: [docs/WEB_ARCHITECTURE.md](../docs/WEB_ARCHITECTURE.md).

```bash
pnpm install
pnpm dev          # http://localhost:5173, proxies /api to 127.0.0.1:8000
pnpm test         # unit tests (rules, game state, config, texts, levels)
pnpm test:e2e     # browser tests (Playwright, stubbed API; desktop + phone)
pnpm check        # Biome lint + format check, TypeScript
pnpm build        # static files in dist/
```

| Path                        | What                                                                                        |
| --------------------------- | ------------------------------------------------------------------------------------------- |
| `src/game/`                 | Rules, game state reducer, engine loop, difficulty levels (config + this browser's changes) |
| `src/lib/`                  | Runtime config (`config.ts`), texts (`i18n.ts`), status line, theme                         |
| `public/config/config.json` | API server(s), difficulty levels, `idleDefragSeconds` (0 = off), read at start-up           |
| `public/locales/*.json`     | UI texts per language, read at start-up                                                     |
| `src/api/`                  | Typed API client; `schema.d.ts` is generated (`pnpm gen:api`)                               |
| `src/components/`           | Board (SVG), dialogs, panels                                                                |
| `src/defrag/`               | Idle "disk defragmenter" easter egg on the start screen: simulation and its timers (#120)   |
| `openapi/v1.json`           | API contract, exported by `scripts/export_openapi.py`                                       |

`public/config/config.json` and `public/locales/*.json` are served with the
page and read when it starts, so a deployment can change them without a
rebuild (Docker mounts them, see `compose.yaml`). The copies in the bundle
are the fallback. Levels can also be tuned per browser from the gear icon;
"Export" turns those changes into a `config.json`.

## Two API servers

A `config.json` can list several servers with the same API, such as this
repository's and the Rust one of
[gomoku-rs](https://github.com/dominik-skorka/gomoku-rs). The level settings
then offer the algorithms of each, and two of them can play one game. To try
it, replace `apiBase` in `public/config/config.json` with:

```json
"apis": [
  { "id": "python", "label": "Python", "base": "/api" },
  { "id": "rust", "label": "Rust", "base": "/api-rust" }
],
```

and run, each in its own terminal:

```bash
uv run gomoku-api                                 # in this repository, port 8000
```

```bash
cargo run --release -p gomoku-api -- --port 8001  # in gomoku-rs
```

```bash
pnpm dev                                          # in web/
```

`API_TARGET` and `API_RUST_TARGET` name other addresses. A level plays on the
first server unless it has an `api` with the id of another. See ADR-8 in
[docs/WEB_ARCHITECTURE.md](../docs/WEB_ARCHITECTURE.md).

## API contract

When the API changes, refresh the contract and the types:

```bash
uv run python scripts/export_openapi.py
```

```bash
pnpm gen:api
```

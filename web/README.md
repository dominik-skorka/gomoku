# gomoku-web

> **Moved.** The page is now developed in
> [gomoku-web](https://github.com/dominik-skorka/gomoku-web). Change it only
> there. Compose has moved to
> [gomoku-deploy](https://github.com/dominik-skorka/gomoku-deploy). This copy
> and the old `compose.yaml`, which builds the page from it, are removed
> together (sub-issue 4 of
> [#265](https://github.com/dominik-skorka/gomoku/issues/265)).
>
> One exception: after a change of the API, regenerate `openapi/v1.json` and
> `src/api/schema.d.ts` here, as described below, and copy both to `gomoku-web`.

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

| Path                        | What                                                                                      |
| --------------------------- | ----------------------------------------------------------------------------------------- |
| `src/game/`                 | Rules, game state reducer, engine loop, difficulty levels, game files (`recording.ts`)    |
| `src/lib/`                  | Runtime config (`config.ts`), texts (`i18n.ts`), status line, theme                       |
| `public/config/config.json` | API server(s), difficulty levels, `idleDefragSeconds` (0 = off), read at start-up         |
| `public/locales/*.json`     | UI texts per language, read at start-up                                                   |
| `src/api/`                  | Typed API client; `schema.d.ts` is generated (`pnpm gen:api`)                             |
| `src/components/`           | Board (SVG), dialogs, panels                                                              |
| `src/defrag/`               | Idle "disk defragmenter" easter egg on the start screen: simulation and its timers (#120) |
| `openapi/v1.json`           | API contract, exported by `scripts/export_openapi.py`                                     |

`public/config/config.json` and `public/locales/*.json` are served with the
page and read when it starts, so a deployment can change them without a
rebuild (Docker mounts them, see `compose.yaml`). The copies in the bundle
are the fallback. Levels can also be tuned per browser from the gear icon, and
"Add level" there makes a named copy of the level on view, to tune, rename or
delete. "Export" turns the changes and the own levels into a `config.json`.

## Two API servers

`public/config/config.json` lists two servers with the same API: this
repository's and the Rust one of
[gomoku-rs](https://github.com/dominik-skorka/gomoku-rs). The level settings
offer the algorithms of each, and two of them can play one game. For
development run each in its own terminal:

```bash
uv run gomoku-api                                 # in this repository, port 8000
```

```bash
cargo run --release -p gomoku-api -- --port 8001  # in gomoku-rs
```

```bash
pnpm dev                                          # in web/
```

Without the Rust server everything else works; the level settings only say
that it could not be reached. `API_TARGET` and `API_RUST_TARGET` name other
addresses. A level plays on the first server unless it has an `api` with the id
of another. See ADR-8 in
[docs/WEB_ARCHITECTURE.md](../docs/WEB_ARCHITECTURE.md).

## API contract

When the API changes, refresh the contract and the types:

```bash
uv run python scripts/export_openapi.py
```

```bash
pnpm gen:api
```

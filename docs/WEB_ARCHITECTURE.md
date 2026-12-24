# Web architecture

> **Moved.** The page is described in
> [gomoku-web](https://github.com/dominik-skorka/gomoku-web/blob/main/docs/WEB_ARCHITECTURE.md),
> running and operating the website in
> [gomoku-deploy](https://github.com/dominik-skorka/gomoku-deploy/blob/main/docs/ARCHITECTURE.md).
> Change them only there. This copy is removed with `web/` (sub-issue 4 of
> [#265](https://github.com/dominik-skorka/gomoku/issues/265)).

How the Gomoku website is built, run and operated: the browser game in
`web/`, the REST API in `packages/gomoku-fastapi`, the same API in Rust from
[gomoku-rs](https://github.com/dominik-skorka/gomoku-rs), and the containers in
`deploy/` and `compose.yaml`.  Work on the website is tracked in
[issue #82](https://github.com/dominik-skorka/gomoku/issues/82).

## Goals

| Goal | How it is met |
|---|---|
| Runs on a laptop and on any host | One `compose.yaml`; the same images everywhere |
| Modular, each part replaceable | Four images (`api`, `api-rust`, `web`, `edge`), each rebuilt, upgraded and restarted alone |
| Survives failures | Stateless API replicas; restart policies + healthchecks + autoheal; the proxy retries another replica |
| Scales | `docker compose up --scale api=N`; the edge balances over every replica |
| Modern look on phone, tablet and laptop | React 19 SPA, responsive layout, SVG board, light/dark theme |
| Versioned | SemVer per component, `/version.json` (web) and `/v1` + OpenAPI (API) |
| Observable | `/healthz` per container, request IDs end to end, Logfire traces (see [DIAGNOSTICS](DIAGNOSTICS.md)) |

## Components

```mermaid
flowchart LR
  subgraph Browser
    UI["React SPA<br/>game state + rules"]
  end
  subgraph Host["docker compose"]
    E["edge<br/>Caddy: TLS, routing,<br/>load balancing"]
    W["web<br/>Caddy: static files"]
    A1["api #1<br/>FastAPI + brains"]
    A2["api #N"]
    R["api-rust<br/>gomoku-rs: axum + brains"]
    H["autoheal"]
  end
  UI -- "HTTPS /" --> E
  UI -- "HTTPS /api/v1/move<br/>/api-rust/v1/move" --> E
  E -- "/*" --> W
  E -- "/api/* (prefix stripped)" --> A1
  E -.-> A2
  E -- "/api-rust/* (prefix stripped)" --> R
  H -. "restart if unhealthy" .-> A1
  H -.-> W
  H -.-> R
```

| Component | Image | Technology | Responsibility |
|---|---|---|---|
| `web` | `gomoku-web` | React 19, Vite 8, TypeScript 6, Tailwind CSS 4, Motion | The game UI; built once into static files served by Caddy |
| `api` | `gomoku-api` | Python 3.14 free-threaded, FastAPI, uvicorn (`packages/gomoku-fastapi/Dockerfile`) | Asks a brain for a move (`POST /v1/move`); stateless; Numba kernels precompiled in the image |
| `api-rust` | `gomoku-api-rust` | Rust, axum (`Dockerfile` of gomoku-rs at the commit named in `compose.yaml`) | The same API with the engines of the Rust port |
| `edge` | `caddy` | Caddy 2.11 | The only published port: TLS (automatic certificates), `/api` and `/api-rust` routing, load balancing, security headers |
| `autoheal` | `willfarrell/autoheal` | — | Restarts containers whose healthcheck turns `unhealthy` |

Inside `web`, the start screen has an easter egg (#120): left idle for
`idleDefragSeconds` (config.json, default 30, `0` = off), the board turns
into a disk being defragmented, inspired by the Windows 95/98
defragmenter but in the site's own style (#122). It lives in
`web/src/defrag/`: a pure, seedable simulation (`defrag.ts`) and its timers
(`useDefrag.ts`). Board only paints its colours (the `paint` prop). The
simulation never touches the game state, so it cannot reach the grid, the
move list or the engine. Starting a new game removes it.

## A move, end to end

```mermaid
sequenceDiagram
  participant U as Player
  participant B as Browser (React)
  participant E as edge (Caddy)
  participant A as api replica
  U->>B: taps a point
  B->>B: place stone, check five-in-a-row
  B->>E: POST /api/v1/move {board, side_to_move, brain}
  E->>A: POST /v1/move (least-connections replica)
  A->>A: brain.get_move() in a worker thread
  A-->>E: 200 {move, settings, engine} + X-Request-ID, API-Version
  E-->>B: 200
  B->>B: place engine stone, check for a win
```

## Decisions

### ADR-1: Game state lives in the browser

**Decision.** The browser holds the board, applies the rules (`web/src/game/`)
and sends the whole position to the stateless `POST /v1/move`.  The
stateful `/v1/games` sessions stay in the API for other clients but the
website does not use them.

**Why.** Sessions are kept in one process's memory: a restart loses every
game and a second replica cannot see the first one's games (sticky sessions
or Redis would be needed).  Stateless calls make every replica equivalent,
so replicas can be added, killed or upgraded mid-game without a player
noticing.  The cost is a second copy of the win rule (about 30 lines of
TypeScript, unit-tested against the same cases as `gomoku.rules`).

**Revisit when** accounts, saved games or multiplayer arrive: then
sessions move to a shared store (Redis/Valkey) behind the existing API.

### ADR-1a: Each colour is a human or an engine

**Decision.** Game settings name a player kind per colour (`black`,
`white`: `human` or `engine` at a difficulty preset).  Human vs engine,
human vs human (one device, taking turns) and engine vs engine all follow
from that one model; the engine loop simply asks `POST /v1/move` whenever
an engine plays the side to move.

**Engine vs engine** plays itself, with pause, single step and a delay
between moves (none, 0.5 s, 1.5 s) so a game can be followed.  When the
API rate-limits a fast game (`429`), the client waits for `Retry-After`
and retries by itself.

**Resign** ends the game for the human whose turn it is (in human vs
human: the side to move), after a confirmation, and cannot be undone.
**Move navigation** (⏮ first move, ◀ ▶, ⏭ latest; under the board on phones and tablets, above the move list on desktop; Home / ← / → / End, or a click in the move
list) only *shows* earlier positions: the game, an engine thinking in the
background included, goes on, and ⏭ catches up with it.  Playing from an
earlier position is what Undo is for; it is offered only on the latest
position (⏭ first), so it is always clear which moves it takes back.

**Player bars** frame the board chess-style: White above, Black below,
each with an avatar frame (a placeholder until avatars exist), the
player's name, what they are doing (thinking, paused, an API error with
Retry, the result) and a clock.  The clock counts the time a player has
spent in the game, chess-style: a human's from the start of each turn,
an engine's only while its request is in flight, so pauses and errors do
not count.  Undo takes the time of the undone moves back.

**Saving and loading** (`web/src/game/recording.ts`) use the recording
format of the CLIs
([RECORDING.md](../packages/gomoku/docs/RECORDING.md)), so a file goes both
ways: `gomoku playback` shows a game saved here, and the page shows one
recorded by the Python or the Rust CLI.  Both happen in the browser; no
file reaches a server.  A game can be saved at any moment, but loaded only
while none is being played, so loading never costs a game in progress.
The file is untrusted: its size, structure, every move and the result are
checked against the rules before the game on screen is replaced.

A file also says what played, because a level's name or its changes mean
nothing once the engines have moved on.  Each reply to a move carries every
setting it was played with and the server's build (`settings`, `engine`):
only the server knows them after its defaults and its time cap.  The reducer
keeps them with the move, so a level edited during the game, a server
updated or "Play on" with other players leaves the earlier moves as they
were, and saving asks no server.  A server that does not send them still
plays; the file then has `engine: null`.

A loaded game lives in the same reducer, marked as a replay: nobody is to
move, no engine is asked and no clock runs, while the board, the move list
and the navigation work as in any game.  It opens at its first move and
shows the result at the last one.  If it is not over, **Play on** asks who
plays each colour and turns it into an ordinary game from its last move.
The API's move request has no win length, so only games of five in a row
can be played on.

**Playing on with an engine of the file** (`web/src/game/fit.ts`).  The
dialog offers "As in the file", and asks the servers about it when it opens.
The engine is the same if its program (`engine.name`) and its name are.  Of
several servers of that program one with the file's commit is taken, else the
one the file names, else the first; of several with that commit, the one the
file names.  A server that hangs is waited for 5 s at most.  The one taken is asked with
`POST /v1/brains/{name}/settings` whether it can play with the file's
settings, so the page repeats no rule of any engine:

| Answer | What the dialog does |
|---|---|
| All settings accepted, same commit | "As in the file" is chosen |
| All accepted, another commit or one not known exactly | The same, with a note that the engine may have changed.  The commit changes with every merge, so requiring the same would leave no old file to play on |
| Settings the file lacks, or values the server limits (its time cap) | The same, and the note lists them with the server's values |
| A setting is unknown or its value not allowed; no server has the engine | The note says which; the user chooses a level |
| The file does not hold all settings (`engine` is `null`) | The same |
| A server does not answer, or is too old to be asked | Retry, or a level |

Settings are taken whole or not at all, and no level stands in for the
engine silently: Start waits for a choice.  From then on the engine plays
like a level that is in no list (`SideSettings.file`), with the settings the
server answered.  If the server refuses a move all the same, because it was
updated since, the player's bar offers to choose another player.

### ADR-7: The web UI owns its configuration; the API stays generic

**Decision.** What a difficulty level is, which engine and parameters it
uses, and every text the page shows belong to the web UI, not to the API
or `gomoku.toml`.  They live in files the web container serves and the page
reads at start-up:

| File (repository) | Served at | Holds |
|---|---|---|
| `web/public/config/config.json` | `/config/config.json` | `apiBase` or `apis[]` (ADR-8), `defaultLevel`, `levels[]`: `id`, `label`, `api`, `brain`, `overrides`, `typicalSeconds` (`label`, `api`, `overrides` and `typicalSeconds` are optional) |
| `web/public/locales/en.json`, `pl.json` | `/locales/<lang>.json` | All UI texts; level names under `levels.<id>`, for levels without a `label` |

The API only receives what it always accepted: a `brain` name and
`brain_overrides`.  The level editor (gear icon) builds its form from the
engines' settings schemas (`GET /v1/brains`), so a new engine parameter
appears there without a web change.  Each field shows the value a move
uses: the level's override, or what the server plays with
(`GET /v1/brains/{name}/settings`: the `gomoku.toml` alias, the brain's
defaults and the server's time cap; generic engine information, no
client concepts).  Values that differ from the server's (the defaults) are
highlighted, with the default beside them and a button back to it; a
value equal to the default is not stored as an override.  Explanations
from the schema sit in (i) tooltips (hover, focus, or tap on touch).

Nested settings (e.g. `threats.own.split_fours`, the `fallback` alpha-beta
tuning of the threat brain) are collapsible groups.  The API merges
`brain_overrides` one level deep, so a change inside a group sends the
whole top-level group: the server's values with the change applied
(sending only the changed key would reset the group's other values to
their schema defaults).  A group back at the server's values is no
longer overridden.

**Why.** The engine and its API serve any client; client concepts (levels,
their names in two languages) would make them specific to this one.
Reading the files at run time means changing a level or a text needs an
edit and a browser refresh, not a rebuild.

**Layers.**  Levels in use = `config.json` levels, with this browser's
changes from the level editor on top, then the player's own levels (both in
localStorage).  "Restore" drops the changes; "Export" downloads the levels in
use as a `config.json`, to make them everyone's default.  Settings shared
across devices wait for user accounts.

**Own levels (#251).**  "Add level" copies the level on view: server, engine
and parameters.  Only own levels can be renamed and deleted.

- They are stored apart from the changes, in `gomoku.ownLevels` (a list of
  `id`, `label`, `api`, `brain`, `overrides`), so `config.json` stays the base
  of the shipped levels, and "Restore all" never deletes an own level.
- The `id` is generated and never shown: a rename keeps saved games' choices.
  The `label` is shown as typed in every language; it has 1-24 characters and
  differs from the other levels' names (hidden ones too), ignoring case.
- The New game dialog has a drop-down list of the levels for each colour, so
  their number does not change its size.  An own level's think time is unknown:
  the list names its engine (and its server, if there are several) instead.
- A deleted level's place, in a running game or a saved choice, is taken by
  the default level.
- An own level on a server that `config.json` no longer lists is hidden but
  kept.  One whose `id` is in `config.json`, because an exported file was
  deployed, gives way to the level there.
- Each save starts from what is stored, and other tabs follow it (`storage`
  event), so two tabs do not overwrite each other's levels.  A save that
  fails (storage full) stays on its page and goes with the next one that
  works.  The changes to the shipped levels are saved the same way.

**Safety nets.**  A missing or invalid `config.json` falls back to the
copy built into the bundle (the console says what is wrong); a locale
file with missing keys is filled from the bundled English; a level
without a `label` and without a translation shows its id.  Parameters
without an override are not sent, so the server's own settings apply
(they may differ from the schema defaults, e.g. `vcf_depth` in
`gomoku.toml`, which is why the editor asks the server rather than
showing schema defaults).  Settings that name server files
(`opening_book`) are never offered: the API leaves them out of the
schemas and the effective settings (see below).

**Server-only settings.**  `brain_overrides` are merged into the settings a
brain is built from, so a free-form file path there would let any client
make the server probe and parse arbitrary files (#113).  Settings marked
`SERVER_ONLY` (`gomoku.settings`; today `opening_book`, also inside the
threat brain's `fallback`, and any plug-in setting marked the same way)
therefore keep the value the server resolved from `gomoku.toml` or the
defaults: an override repeating it is accepted (the web sends whole
nested groups), one changing it is a 422 `invalid_brain_overrides` naming
the setting, checked before the brain and its file access are built.  The
API does not publish them, so clients never learn the server's paths.

### ADR-8: Several API servers, chosen per level

**Context.** The Rust port ([gomoku-rs](https://github.com/dominik-skorka/gomoku-rs))
serves the same `v1` API.  Players should be able to pick engines from both
servers, also against each other in one game (#242).  `compose.yaml` runs
both, and the shipped `config.json` lists both (#244).

**Decision.** `config.json` may list several servers in `apis` instead of
the one `apiBase`; a level names its server in `api`, and without it plays
on the first:

```json
{
  "apis": [
    { "id": "python", "label": "Python", "base": "/api" },
    { "id": "rust", "label": "Rust", "base": "/api-rust" }
  ],
  "defaultLevel": "hard",
  "levels": [
    { "id": "medium", "api": "rust", "brain": "alphabeta", "overrides": {}, "typicalSeconds": 1 },
    { "id": "hard", "brain": "alphabeta", "overrides": {}, "typicalSeconds": 1 }
  ]
}
```

The level editor groups the algorithms by server and reads schemas and
values from the level's own server.  Every move goes to the server of the
level that plays; the game state is in the browser (ADR-1), so the servers
need not know about each other.  With several servers the player bars name
the engine and its server.  With one server nothing looks different.

**Alternatives.**

| Option | Why not |
|---|---|
| Choose the server per colour in the New game dialog | A level edited for one server may not exist on the other (`mcts` is Python only), and its parameters would be edited against one server's defaults |
| A gateway that merges both servers' engines into one list | A new service, and engine names would need a prefix that the API does not know |
| Fall back to the other server when one is down | The game would continue with another engine unnoticed |

**Consequences.**

- `compose.yaml` pins the commit of gomoku-rs, so its engines change only with
  a change here.  Following its `main` would change them unnoticed; a
  published image needs a registry (#111).
- The edge does not wait for the Rust server to be healthy: the site works
  without it.
- A duel of the same engine needs two levels, e.g. Medium on Rust and Hard
  on Python.
- A server that is down only hides its own engines; a level on it keeps its
  server and shows the error with Retry.
- Choosing another engine or server clears the level's parameters, because
  defaults and ranges may differ.
- A change made in the page is saved with its server, so reordering `apis`
  does not move it.  One saved under `apiBase` names none and plays on the
  first server.  A change for a server that `config.json` no longer lists is
  ignored.
- The TypeScript types come from the Python server's OpenAPI document
  (ADR-4).  The other server has to stay compatible with it.

**Validation.** `web/e2e/game.spec.ts` ("several servers"): a stub per
server, each with its own values; `config.test.ts` and `levels.test.ts` for
the configuration and saved changes.

### ADR-2: A static SPA, not a server-rendered framework

**Decision.** React + Vite, built to static files.  No Next.js/SSR.

**Why.** A game behind a board has nothing to render on the server and no
SEO beyond one page.  Static files need no Node process in production,
cache perfectly (hashed bundles are immutable), and roll back by switching
an image tag.  React was chosen over Svelte for the size of its ecosystem.

### ADR-3: Same origin through an edge proxy

**Decision.** Caddy serves the site and proxies `/api/*` to the API and
`/api-rust/*` to the Rust API on the same origin; uvicorn runs with
`--root-path /api`.

**Why.** No CORS configuration, one certificate, one place for security
headers.  Caddy obtains and renews TLS certificates by itself, so moving
from the laptop (`SITE_ADDRESS=:80`) to a domain is one variable.

**Client addresses.** Both APIs count their rate limits per client, whom the
edge names in `X-Forwarded-For`.  Caddy replaces that header when a client
sends it.  The Rust server believes it only from private networks
(`GOMOKU_API__TRUSTED_PROXIES` in `compose.yaml`): if Docker is set up to use
other addresses, add them, or all players share one limit.  Another proxy in
front of the edge needs `trusted_proxies` in the Caddyfile; keep it to that
proxy's address, and if the address is public, add it to the Rust server's
list too.

### ADR-4: TypeScript types generated from OpenAPI

**Decision.** `web/openapi/v1.json` is exported from the running app code
(`scripts/export_openapi.py`), and `web/src/api/schema.d.ts` is generated
from it.  CI fails if either is stale.

**Why.** An incompatible API change then breaks the web build in the same
pull request, never the game in production.  The API's own contract test
(`tests/test_api_contract.py`) already forbids breaking changes inside `v1`.

### ADR-5: Docker Compose, not Kubernetes

**Decision.** One Compose file for the laptop and for a single host.

**Why.** A few services do not justify a cluster's operating cost.  The
images are plain OCI images, so moving to Kubernetes, Fly.io or Cloud Run
later changes deployment files, not the application.

**Caveat.** Docker restarts a container when its process exits, not when
its healthcheck fails.  The `autoheal` container closes that gap; it needs
read access to the Docker socket, which is acceptable on a single-purpose
host.

### ADR-6: Free-threaded Python in the API image

**Decision.** The image runs CPython 3.14t (no GIL) installed by `uv`, and
uvicorn's pure-Python `h11` parser.

**Why.** It is the project's interpreter (`.python-version`): brains that
probe in parallel really run in parallel.  `httptools` has not declared
free-threading support, and importing it would turn the GIL back on.

## Versioning

| Component | Version source | Where to see it |
|---|---|---|
| Web | `web/package.json` + git revision | Page footer, `GET /version.json` |
| API (server) | `packages/gomoku-fastapi/pyproject.toml` | `info.version` in `GET /api/openapi.json` |
| API (contract) | URL major version `v1` (AIP-185) | `API-Version` response header, `GET /api/versions` |
| Engines | The commit each server was built from | `engine` in `GET /api/v1/brains/{name}/settings` and under `/api-rust` |
| Images | Build args `VERSION`, `REVISION` | OCI labels `org.opencontainers.image.version` / `.revision` |

## Running it

```bash
docker compose up --build
```

Then open <http://localhost:8080>.  The API's interactive docs are at
<http://localhost:8080/api/docs>.

To serve your own plug-ins (see
[WRITING_A_BRAIN.md](WRITING_A_BRAIN.md#on-the-website)), name them when
building:

```bash
GOMOKU_PLUGINS=/plugins/greedy-brain docker compose up --build
```

The Rust server is built from GitHub.  To use a local checkout of gomoku-rs
instead:

```bash
GOMOKU_RS_CONTEXT=../gomoku-rs docker compose up --build
```

Its `engine.revision` is then that path.  For the commit, with `-dirty` after
local changes, set `GOMOKU_RS_REVISION` to the output of

```bash
git -C ../gomoku-rs describe --always --abbrev=40 --dirty --exclude '*'
```

The API image reads its own commit from the checkout while it is built.  The
revision ends in `-dirty` if a file of the server was changed after the
commit, and is `unknown` without Git data: in a ZIP download, in a
`git worktree` and for `uv run gomoku-api`.  `GOMOKU_REVISION` replaces it.

To take a newer engine, change the commit in `compose.yaml` (both places) and build again
(see [Operating](#operating)).

For frontend development with hot reload, run the API (from source or in
its container) and Vite separately:

```bash
uv run gomoku-api
```

or

```bash
docker compose -f compose.yaml -f compose.dev.yaml up --build api
```

```bash
cd web && pnpm install && pnpm dev
```

Vite proxies `/api` to `127.0.0.1:8000` exactly as Caddy does in production,
and `/api-rust` to `127.0.0.1:8001`.  Add `api-rust` to the `docker compose`
command above to run the Rust server there; without it the page only lacks
its engines ([web/README.md](../web/README.md#two-api-servers)).

### Configuration

| Variable | Default | Meaning |
|---|---|---|
| `HTTP_PORT` | `8080` | Port published on the host |
| `SITE_ADDRESS` | `:80` | Caddy site address; a domain name enables automatic HTTPS |
| `GOMOKU_RATE_LIMIT_DEFAULT` | `240/minute` | Per-IP limit on every endpoint of both APIs, per server and replica |
| `GOMOKU_RATE_LIMIT_COMPUTE` | `60/minute` | Per-IP limit on `/v1/move` of both APIs, per server and replica |
| `GOMOKU_MAX_TIME_LIMIT_S` | `10` | Upper bound on a brain's think time per request, both APIs |
| `GOMOKU_RS_CONTEXT` | the pinned commit on GitHub | Source of the Rust server: a directory or a git URL |
| `GOMOKU_REVISION` | the commit of the checkout; `unknown` for the web image | Revision of the API and web images |
| `GOMOKU_RS_REVISION` | the pinned commit, or `GOMOKU_RS_CONTEXT` | Revision of the Rust server.  Every visitor can read it: set it when `GOMOKU_RS_CONTEXT` is a URL with a password or token |
| `LOGFIRE_TOKEN` | empty | Ship traces to Logfire when set |
| `GOMOKU_VERSION`, `GOMOKU_WEB_VERSION`, `GOMOKU_RS_VERSION` | `dev` | Image tags to run |

The web UI's own settings (API address, difficulty levels, the idle
defragmenter's delay, texts) are in
`web/public/config/config.json` and `web/public/locales/`, mounted into the
web container (see ADR-7): edit, then refresh the browser.  The directories
are mounted, not single files, because a single-file bind mount keeps the
old content after an editor replaces the file.

Rate limits are kept in each replica's memory, so with N replicas a client
can get up to N times the limit.  That is fine for abuse protection; a
shared limit would need Redis.

### Operating

| Task | Command |
|---|---|
| Status of every container | `docker compose ps` |
| Logs of one component | `docker compose logs -f api` |
| Restart one component | `docker compose restart api` |
| Upgrade only the web UI | `docker compose up -d --build web` |
| Update the Rust engine, after changing its commit in `compose.yaml` (both places) or `GOMOKU_RS_CONTEXT` | `docker compose up -d --build api-rust` |
| Run without the Rust engine | `docker compose stop api-rust` |
| Run three engine replicas | `docker compose up -d --scale api=3` |

### Building behind a TLS-intercepting proxy

All Dockerfiles, also that of gomoku-rs, accept an optional extra CA certificate as a build secret:

```bash
docker build --secret id=extra_ca,src=/path/to/ca.pem -f packages/gomoku-fastapi/Dockerfile .
```

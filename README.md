# Gomoku
![Gomoku — Five in a Row, powered by Python](assets/gomoku-banner.png)

A **Gomoku (Five in a Row)** engine with multiple AI brains, a terminal
interface, game recording, diagnostics, and opening book support.

Part of the [Gomoku project](https://github.com/dominik-skorka/gomoku-deploy): start there for the map of all
repositories and the documentation of the whole.

## About this project

This is a fun project I started back as a university student. It was meant
to be a testing ground for learning:

- Python
- algorithms
- object-oriented programming and design patterns
- git
- testing
- documentation
- the theory of two-player zero-sum games

Over the years, new tools and technologies have come along, and the project
adopts them as they appear:

- GitHub and continuous integration
- free-threaded Python (no GIL)
- uv as the package manager
- Pydantic
- AI-assisted development

## Quick Start

```bash
# Install dependencies
uv sync

# Play as Black (keyboard) against the strongest AI (threat brain)
uv run gomoku play --black keyboard --white threat

# Watch two AIs play each other
uv run gomoku play --black threat --white alphabeta --record

# Replay a recorded game
uv run gomoku playback recordings/gomoku_20260405_143012.json
```

![Brain vs brain — Gomoku gameplay](assets/brain_vs_brain.png)

### Play in the browser

[gomoku-deploy](https://github.com/dominik-skorka/gomoku-deploy) runs the website:

```bash
git clone https://github.com/dominik-skorka/gomoku-deploy.git
cd gomoku-deploy
docker compose up -d
```

Open <http://localhost:8080>.  You can play against the engines of this repository
and of the Rust port, [gomoku-rs](https://github.com/dominik-skorka/gomoku-rs), or
let them play each other.

![Gomoku in the browser — computer vs computer](assets/web_game.png)

## Features

| Feature | Description |
|---------|-------------|
| **6 AI brains** | Random, minimax, negamax, alpha-beta (8 enhancements), threat (VCF/VCT/PNS), MCTS |
| **Human play** | Keyboard input via terminal |
| **Game recording** | Incremental JSON with MD5 checksums |
| **Diagnostics** | Per-move brain internals (`.diag.jsonl`) + `gomoku analyze` blunder/time-spike reporter |
| **Opening book** | Hardcoded + file-based with 8-fold symmetry |
| **Configuration** | TOML + environment variables + CLI flags |
| **Observability** | Pydantic Logfire instrumentation |
| **JIT acceleration** | Optional Numba-compiled evaluation and bitboard |

## Architecture

The project is a **uv workspace** with four packages:

```
gomoku-cli ─────┐
  CLI, tooling  ├──▶  gomoku-brain  ──▶  gomoku (core)
gomoku-fastapi ─┘       AI brains          Board, rules, models
  HTTP API
```

- **gomoku** — Core engine: board, rules, game loop, recording, configuration.
- **gomoku-brain** — AI move providers: threat search, alpha-beta, MCTS, evaluation.
- **gomoku-cli** — Terminal interface: game display, keyboard input, playback,
  and the `match` / `review` strength tools.
- **gomoku-fastapi** — Versioned HTTP API over the engine and brains (see its
  [README](packages/gomoku-fastapi/README.md)).

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the full architecture
description.

## AI Brains

| Brain | Algorithm | Strength | Best at |
|-------|-----------|----------|---------|
| `random` | Uniform random | Weakest | Testing |
| `minimax` | Classic minimax | Weak | Educational |
| `negamax` | Negamax | Weak–medium | Educational |
| `alphabeta` | Negamax + alpha-beta + 8 enhancements | Strong | Positional play |
| `threat` | VCF + PNS/VCT + alpha-beta fallback | **Strongest** | Tactical endgame |
| `mcts` | PUCT + heuristic priors | Medium | Exploratory play |

The **threat brain** is the strongest — it chains forcing moves (threats the
opponent must answer) up to 20 plies deep, then falls back to alpha-beta for
non-tactical positions.

To write your own brain or evaluation, see
[docs/WRITING_A_BRAIN.md](docs/WRITING_A_BRAIN.md).

## CLI Commands

| Command | What it does |
|---------|--------------|
| `gomoku play` | Starts a game: you against a brain, or two brains |
| `gomoku playback` | Replays a recorded game |
| `gomoku analyze` | Lists suspect moves of a game recorded with diagnostics |
| `gomoku generate-book` | Builds an opening book |
| `gomoku match` | Plays many games between two engines and reports which is stronger |
| `gomoku review` | Plays a few games and checks every move for blunders |
| `gomoku bench` | Compares the speed of two engines |

```bash
# Brain settings go after its name
uv run gomoku play --black threat,time_limit_s=2 --white alphabeta,depth=4

# Is one setting stronger than another?
uv run gomoku match --a brain=alphabeta,depth=3 --b brain=alphabeta,depth=4 --games 40
```

Inside the repository, games and brains take their settings from
[`gomoku.toml`](gomoku.toml).  All options and settings: [docs/CLI.md](docs/CLI.md).

## Documentation

| Document | Description |
|----------|-------------|
| [docs/CLI.md](docs/CLI.md) | Commands, options, brain settings and configuration |
| [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) | Checks, CI, security scans and releases |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Workspace structure, packages, data models, configuration system |
| [docs/WRITING_A_BRAIN.md](docs/WRITING_A_BRAIN.md) | Tutorial: write a plug-in (a brain or a search strategy), install it, play, match and test it |
| [docs/THREATS.md](docs/THREATS.md) | Threat classification, pattern scoring, fork detection, defensive strategies |
| [docs/OPENING_BOOK.md](docs/OPENING_BOOK.md) | 8-fold symmetry, hardcoded and file-based books, generation |
| [docs/DIAGNOSTICS.md](docs/DIAGNOSTICS.md) | Per-move diagnostics: format, context API, reading and analysing output |
| [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) | Manual for analysing games — blunders, mistakes, inefficiencies, root causes, fixes |
| [packages/gomoku-brain/docs/THREAT_BRAIN.md](packages/gomoku-brain/docs/THREAT_BRAIN.md) | VCF, VCT, PNS algorithms with pseudocode and examples |
| [packages/gomoku-brain/docs/ALPHABETA_BRAIN.md](packages/gomoku-brain/docs/ALPHABETA_BRAIN.md) | Eight alpha-beta enhancements with worked examples |
| [packages/gomoku-brain/docs/MCTS_BRAIN.md](packages/gomoku-brain/docs/MCTS_BRAIN.md) | PUCT, heuristic priors, Dirichlet noise, VCF safety gate |
| [packages/gomoku/docs/RECORDING.md](packages/gomoku/docs/RECORDING.md) | Game recording JSON format, playback controls, Python API |
| [CHANGELOG.md](CHANGELOG.md) | What changed in each version |

## Development

```bash
uv sync
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run pyright
```

Work follows [AGENTS.md](AGENTS.md): every change starts from an accepted issue
and lands through a reviewed pull request.  CI, security scans and releases:
[docs/DEVELOPMENT.md](docs/DEVELOPMENT.md).

## License

Released under the [MIT License](LICENSE).

## AI diligence statement

This project is developed with AI assistance. See the
[AI diligence statement of the project](https://github.com/dominik-skorka/gomoku-deploy#ai-diligence-statement).

The original Python project was designed and written by the author many years
ago without AI assistance. AI assistance has been used since 2025.

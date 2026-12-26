# Changelog

What changes for users of the engines, the CLI and the REST API, newest version first. A version has a section `## X.Y.Z - YYYY-MM-DD`, written by the pull request that releases it; its text becomes the text of the [GitHub Release](https://github.com/dominik-skorka/gomoku/releases). Versions follow [Semantic Versioning](https://semver.org/).

## 0.7.1 - 2026-12-26

Engines play as in 0.7.0, and requests and replies of the REST API are the same.

Fixed:

- Known vulnerabilities in packages that the server uses. A small crafted upload to `POST /v1/analyze` could keep the server busy for over a second; the website does not offer this route to the public (starlette, [GHSA-g2cf-gvmv-xqv6](https://github.com/Kludex/starlette/security/advisories/GHSA-g2cf-gvmv-xqv6)). Fixed versions of Logfire, urllib3, python-multipart and python-dotenv come with it, and the container image has Python 3.14.11 instead of 3.14.6 ([#295](https://github.com/dominik-skorka/gomoku/pull/295), [#297](https://github.com/dominik-skorka/gomoku/pull/297)).

If you install the server without `uv.lock`, it now needs at least FastAPI 0.168.3, Logfire 6.3.0, starlette 1.11.2, python-multipart 0.0.37 and uvicorn 0.58.0. The OpenAPI description of the upload has one more line, `"format": "binary"` ([#295](https://github.com/dominik-skorka/gomoku/pull/295), [#297](https://github.com/dominik-skorka/gomoku/pull/297)).

Internal: other packages updated, and a link to the whole project in the README ([#297](https://github.com/dominik-skorka/gomoku/pull/297), [#293](https://github.com/dominik-skorka/gomoku/pull/293)).

## 0.7.0 - 2026-12-25

Engines play differently in the REST API:

- `minimax` and `negamax` now end near the server's `max_time_limit_s` (10 seconds by default), as the other engines did before. They play the move of the last depth they finished, so at depth 3 (the default) or more it may be a weaker move than in 0.6.0 ([#289](https://github.com/dominik-skorka/gomoku/pull/289)).

Other changes of the REST API that a client may notice:

- A server works on one search per core of the machine at once; `[api] max_parallel_searches` sets another number. A further request waits up to the time limit and one second, and is then answered with status 429, `server_busy` and `Retry-After`; with `max_time_limit_s = 0` it waits without end. The same holds for a second `think` of a game whose first one still runs. Set the number yourself where a container may use fewer cores than the machine has ([#289](https://github.com/dominik-skorka/gomoku/pull/289)).
- `probe_threads` of a request is cut to the server's own value ([#289](https://github.com/dominik-skorka/gomoku/pull/289)).

New:

- `time_limit_s` for `minimax` and `negamax`, also in `gomoku.toml` and in the programs. Without it they search as before. Games recorded by `gomoku play` name the setting ([#289](https://github.com/dominik-skorka/gomoku/pull/289)).

Faster:

- The container image answers the first move after a start as quickly as later ones on every CPU. Before, a CPU other than the build machine's could need up to 10 seconds for it ([#285](https://github.com/dominik-skorka/gomoku/pull/285)).

Internal: a weekly check for known vulnerabilities in the packages, and rules for contributors ([#291](https://github.com/dominik-skorka/gomoku/pull/291), [#283](https://github.com/dominik-skorka/gomoku/pull/283), [#287](https://github.com/dominik-skorka/gomoku/pull/287)).

## 0.6.0 - 2026-12-24

The first release. It is 0.6.0 because the server already called itself 0.5.0, and games saved in the browser contain that number.

- Engines `random`, `minimax`, `negamax`, `alphabeta`, `threat` (forced wins by threats) and `mcts`.
- The program `gomoku`: play in the terminal, record and replay games, let engines play a match, check them for tactical blunders, compare their speed, analyse a game, and build an opening book.
- The server `gomoku-api` (package `gomoku-fastapi`): the REST API that the [page](https://github.com/dominik-skorka/gomoku-web) uses. It is also a container image for `linux/amd64`.
- Settings from `gomoku.toml`, environment variables and options; brains and search strategies of your own as plug-ins.

It needs Python 3.14 and is installed from source; see [README.md](https://github.com/dominik-skorka/gomoku/blob/v0.6.0/README.md). The website is run by [gomoku-deploy](https://github.com/dominik-skorka/gomoku-deploy).

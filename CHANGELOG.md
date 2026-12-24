# Changelog

What changes for users of the engines, the CLI and the REST API, newest version first. A version has a section `## X.Y.Z - YYYY-MM-DD`, written by the pull request that releases it; its text becomes the text of the [GitHub Release](https://github.com/dominik-skorka/gomoku/releases). Versions follow [Semantic Versioning](https://semver.org/).

## 0.6.0 - 2026-12-24

The first release. It is 0.6.0 because the server already called itself 0.5.0, and games saved in the browser contain that number.

- Engines `random`, `minimax`, `negamax`, `alphabeta`, `threat` (forced wins by threats) and `mcts`.
- The program `gomoku`: play in the terminal, record and replay games, let engines play a match, check them for tactical blunders, compare their speed, analyse a game, and build an opening book.
- The server `gomoku-api` (package `gomoku-fastapi`): the REST API that the [page](https://github.com/dominik-skorka/gomoku-web) uses. It is also a container image for `linux/amd64`.
- Settings from `gomoku.toml`, environment variables and options; brains and search strategies of your own as plug-ins.

It needs Python 3.14 and is installed from source; see [README.md](https://github.com/dominik-skorka/gomoku/blob/v0.6.0/README.md). The website is run by [gomoku-deploy](https://github.com/dominik-skorka/gomoku-deploy).

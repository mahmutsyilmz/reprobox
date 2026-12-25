# reprobox

Reproduce, shrink and verify application bugs from a portable package.

> **Status: early development.** Nothing here is usable yet.

A bug goes into a small package: how to start the app, the requests and data that
trigger it, and what counts as "the bug". The planned `repro` command then:

- reproduces the bug on demand,
- removes everything the bug does not need,
- checks whether a fix really works,
- turns the bug into a permanent test.

It is meant to work with any app that starts from a command, whatever language it
is written in, and to be usable by both people and coding agents (MCP).

## Development

You need [uv](https://docs.astral.sh/uv/) and [Node.js](https://nodejs.org) (CI uses version 22).
The `rates` sample is a Node app, so its tests fail when `node` is not on the `PATH`.

```sh
uv sync
uv run pytest
```

Design and plan (in Turkish): [`docs/superpowers`](docs/superpowers).

## License

[Apache-2.0](LICENSE)

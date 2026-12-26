# reprobox

Reproduce, shrink and verify application bugs from a portable package.

> **Status: early development.** `repro init`, `repro run` and `repro minimize` work from a
> checkout; there is no release yet.

A bug goes into a small package: how to start the app, the requests and data that
trigger it, and what counts as "the bug". The `repro` command reproduces it on demand and
removes everything the bug does not need. Planned next:

- check whether a fix really works,
- turn the bug into a permanent test.

It is meant to work with any app that starts from a command, whatever language it
is written in, and to be usable by both people and coding agents (MCP).

## Quick start

You need [uv](https://docs.astral.sh/uv/). The repository has small apps with a known bug:

```sh
git clone https://github.com/mahmutsyilmz/reprobox
cd reprobox
uv sync
uv run repro run samples/shop/shop.repro --app samples/shop/broken
```

A package runs commands on your machine, so `repro` first shows them and asks. The answer is
remembered until the package changes; `--yes` skips the question for one run. The result is:

```
REPRODUCED 10/10
```

The same package on the fixed app, `--app samples/shop/fixed`, gives `NOT REPRODUCED 0/10`.

For your own bug, create a package, describe the bug in its `repro.yaml` and run it:

```sh
uv run repro init my-bug.repro
uv run repro run my-bug.repro --app path/to/your/app
```

| Result | Meaning | Exit code |
|---|---|---|
| `REPRODUCED 10/10` | The failure happened in every attempt | 0 |
| `NOT REPRODUCED 0/10` | Every step ran, the failure did not happen | 1 |
| `UNSTABLE 7/10` | It happened only in some attempts | 2 |
| `UNRESOLVED: <reason>` | The app did not start, a step could not finish, ... | 2 |

Exit code 3 means wrong usage, an invalid package or one you did not agree to run.

### Shrink a package

```sh
uv run repro minimize samples/shop/shop.repro --app samples/shop/broken --out shop.min.repro
```

This tries smaller and smaller packages, checks the smallest one ten times and writes it:

```
steps 200 -> 3, files 1 -> 1, lines 2702 -> 5, 95 runs
written: shop.min.repro
```

The original stays as it is, and the new package runs without asking again. No single step, mock
answer, JSON field or line can be removed from the result; mark a step or a mock answer with
`keep: true` to leave it alone.

`--max-runs` and `--max-time` (seconds) stop the shrinking early, and so does Ctrl-C. The smallest
package so far is still checked and written, but it is `not guaranteed minimal` and the exit code
is 2. A package that does not fail in every attempt is not shrunk (also 2).

`repro` is not a sandbox: only run packages you trust.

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

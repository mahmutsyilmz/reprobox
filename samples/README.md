# Sample apps

Small apps with one deliberate bug each. They are the ground truth for `repro`: the bug,
the noise around it and the smallest possible reproduction are all known.

| Sample | Bug | Noise in the package | Smallest reproduction |
|---|---|---|---|
| `shop` (Python, SQLite) | Paying a cancelled order drives the reservation below zero: `ValueError`, 500 | 200 steps, 300 products | 3 steps, 1 product |
| `rates` (Node) | The upstream service answers `{"rate": null}` and the process dies | 10 steps, 5 mock answers, 40 fields | 1 step, 1 answer, only `rate` |
| `report` (Python, command line) | A line with quantity 0 ends in `ZeroDivisionError` | 5000 lines | 1 line |

Each folder holds `broken/`, `fixed/` and the package. `make_package.py` regenerates the
package; edit the script, not its output.

The `shop` server overrides `server_bind` on purpose. The standard `HTTPServer` does a reverse
DNS lookup at start-up, which can stall for many seconds; it did so on macOS in CI.

## Real bugs

`real/` holds bugs from other people's projects. Their `broken/` and `fixed/` only name the
released version to install, so running them needs the internet once and CI leaves them out. The
reports (in Turkish) are in [`docs/gercek-hatalar`](../docs/gercek-hatalar).

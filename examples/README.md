# Examples

Runnable, self-contained demos of mcp-cassette. Nothing here needs the official `mcp`
SDK — the sample servers speak raw JSON-RPC (newline-delimited over stdio, JSON bodies
over Streamable HTTP), which is exactly the transport level mcp-cassette records and
replays.

## Files

| File | What it is |
|---|---|
| `echo_server.py` | An MCP-style stdio server (stdlib only): tools `echo`, `add`, and `summarize`. `echo` returns a random per-call token to make non-determinism visible; `summarize` asks the *client* to sample a summary mid-call (a server-initiated request). |
| `echo_http_server.py` | The same server exposed over Streamable HTTP (stdlib only): one `POST /mcp` endpoint, JSON response mode. The "remote server" for the HTTP examples. |
| `mcp_client.py` | A tiny transport-level JSON-RPC stdio client, including answering server-initiated requests. |
| `mcp_http_client.py` | Its Streamable HTTP twin: POSTs JSON-RPC, echoes the issued `Mcp-Session-Id`. |
| `library_mode.py` | A runnable script using `use_cassette` — the third front door, no pytest involved. Records on the first run, replays on every run after. |
| `library_mode_async.py` | The same script through `use_cassette_async`, the async door, over Streamable HTTP. |
| `lint-pack.toml` | A starter lint pattern pack: copy it, rename the ids, edit the regexes. |
| `pii-pack.toml` | A starter redaction pack: team-specific free-text rules beside the bundled `common` pack. |
| `ci/` | Copy-in configs for the packaged GitHub Action (`cassettes.yml`) and pre-commit hooks (`pre-commit-config.yaml`). |
| `test_echo.py` | Four pytest examples built on the `mcp_cassette` fixture (stdio). |
| `test_echo_http.py` | One pytest example built on `mcp_cassette.server_url` (Streamable HTTP; needs the `[http]` extra — the repo's dev group has it). |
| `test_tripwire.py` | `mcp-cassette check` against the running `echo_server.py`: exit `0` while its tools are unchanged, `5` when they changed. |
| `test_divergence.py` | A changed agent leaves the recording: replay stops at that step, exits `3`, and shows the recorded call beside the new one. |
| `test_redaction.py` | Free-text PII redaction: the three strategies, the stable and env salts, the profile the commit gate checks, separator-folded key globs, a non-JSON-RPC object, and `pii_packs=` on the fixture door. |
| `test_lint_v4.py` | Rules R005 (secrets), R006 (schema text), R007 (lookalike names), `--annotate github`, `--require-redaction`, a pack targeting the `name` surface, unknown rule ids, and multi-cassette arity. |
| `test_claims.py` | The single-writer claim: a second recorder is refused, a `once` session waits and then replays what the writer recorded, the CLI exits `6`, `--force` breaks it, readers share freely. |
| `test_async_door.py` | `use_cassette_async` replaying in the caller's loop, under asyncio and trio. |
| `matchers/` | Two matchers to copy, for `@modelcontextprotocol/server-filesystem` 2.6.0 and `@modelcontextprotocol/server-memory` 2.2.4. |
| `test_example_matchers.py` | Both matchers on a recording of their server: the same files and entries asked for in other groups, and a miss for what was never recorded. |
| `cassettes/` | The committed cassettes those tests replay, plus `pii.mcp.json` (recorded with a redaction pack under the `team-baseline` profile) and three for the lint and drift demos: `tools.mcp.json` (a clean `tools/list` recording), `injected.mcp.json` (the same recording with a deliberately poisoned tool description), and `tools-v2.mcp.json` (the server one version later — poisoned description *and* a changed `inputSchema`). |

## The golden cassette

`cassettes/echo_and_add.mcp.json` is the canonical one: the committed recording behind
`test_echo_and_add`, the core record-once/replay-forever loop. The contract it
demonstrates is the whole point of the library —

1. record once, locally, against the real server;
2. commit the cassette and review it like code;
3. CI only replays and lints, never records.

Step 3 is the one that needs enforcing, and `MCP_CASSETTE_MODE=none` is what enforces it.
Prove replay-only mode against one file or the whole directory:

```bash
MCP_CASSETTE_MODE=none uv run pytest examples/test_echo.py -q   # one file: 4 passed
MCP_CASSETTE_MODE=none uv run pytest examples/ -q               # all examples: 45 passed
```

No server, no network, no credentials. Under `none` a missing cassette fails the run with
`no cassette at <path> and recording is forbidden` rather than quietly recording a new one
— delete `cassettes/echo_and_add.mcp.json` on a scratch branch and run it to see.

## Run them

Everything here lives in the repo, so it runs from a clone. Install the checkout first —
`uv sync`, not `uv add` (inside the clone `uv add mcp-cassette` is a self-dependency
error; see [OP-01.2](../docs/guide/operations/OP-01-install.md#op-012-install-the-package)):

```
uv sync
```

`uv sync` writes `.venv/` and, if the lock was stale, `uv.lock`. To undo it, delete
`.venv/`. Then, from the repo root:

```
uv run pytest examples/                        # replay the committed cassettes (offline, deterministic)
uv run python examples/library_mode.py         # the library door: records once, replays thereafter
MCP_CASSETTE_MODE=none uv run pytest examples/ # same, but forbid recording (what CI does)

# refresh one cassette: delete it, then a normal run re-records just that one
rm examples/cassettes/echo_and_add.mcp.json && uv run pytest examples/
```

The main test suite (`uv run pytest`) does **not** collect `examples/` — `testpaths` is
`tests`, so these stay standalone.

**On re-recording:** `MCP_CASSETTE_MODE=all` force-records *every* test, so it can't
produce a green run here — `test_replay_is_deterministic` asserts a stable token that
only holds on replay, `test_survives_injected_error` uses faults (replay-only), and
`test_http_echo_and_add` only starts its live server when its cassette is missing.
Refresh cassettes per-file instead (delete + default `once` mode, as above).
`fault.mcp.json` can't be regenerated through its own test at all; record it from a
plain `echo` session — e.g. the CLI `record` command below. The lint-demo cassettes
are also CLI-recorded, not test-recorded (see the lint section). `surfaces.mcp.json` is hand-written, which is why
it carries no redaction manifest. `files.mcp.json` and `memory.mcp.json` were recorded once
from the two real servers on made-up data, and the shared folder was then written as
`/srv/shop`.

## What each test shows

- **`test_echo_and_add`** — the core loop. First run (no cassette) records through the
  proxy; every run after replays offline. The agent command is the only thing that
  changes, and the fixture builds it for you.
- **`test_replay_is_deterministic`** — `echo` mints a fresh random token per call, yet two
  replays of the cassette return the *same* token. A live server would not. That
  stability is the entire point of a cassette.
- **`test_survives_injected_error`** — `with_faults` overlays a fault at replay time so
  `tools/call` returns a JSON-RPC error, without touching the recorded cassette. One
  recording drives a whole resilience matrix. Faults fire *after* a request matches, so
  the faulted call must still correspond to a recorded interaction.
- **`test_server_initiated_sampling`** — the `summarize` tool sends a
  `sampling/createMessage` request *to the client* and only answers once the client
  responds. Replay re-emits the recorded sampling request, accepts whatever the client
  answers (the answer comes from an LLM and legitimately differs every run — it is
  never matched against the recording), and only then releases the recorded tool
  result. Change the canned answer in `_answer_sampling` and replay still returns the
  recorded summary.
- **`test_http_echo_and_add`** — `mcp_cassette.server_url(real_url)` is the HTTP
  analog of `server_command`: the fixture hands back a local `/mcp` URL to plug into
  the agent's config. First run it is a recording proxy in front of the real server;
  every run after it is a local mock server rebuilt from the cassette — the test then
  passes a *dead* URL to prove the remote is never contacted.
- **`test_tripwire.py`** — `mcp-cassette check` starts `echo_server.py` and compares its tool
  list with a committed cassette. Against `tools.mcp.json` nothing changed and it exits `0`;
  against `tools-v2.mcp.json` it exits `5` and names the changed `echo` tool. See
  [HT-09](../docs/guide/how-to/HT-09-gate-a-drifting-server.md).
- **`test_divergence.py`** — the agent echoes different text than it did when the cassette was
  recorded. Replay stops at step 2 with exit `3` and a diff of the two calls, and the later
  `add` call is never answered. See
  [OP-05](../docs/guide/operations/OP-05-runbook-replay-misses.md).

The v4 tests below record into pytest's temporary directory or only read committed
cassettes. `MCP_CASSETTE_MODE` outranks the library door's `mode=` argument, so the
tests that record (`test_redaction.py`, and the writer test in `test_claims.py`) unset
it first: they drive the bundled stdlib server, never a live one, so replay-only CI
has nothing to protect there.

- **`test_redaction.py`** — a request carrying `alice@example.com` and `EMP-123456` is
  recorded with `pii_packs=[pii-pack.toml]`. The agent sees the live answer unaltered;
  the cassette holds `<EMAIL>_<12 hex>` pseudonyms and a manifest naming the `common`
  and `team` packs by sha256. Replay re-applies the same rules to the agent's raw
  request, so it still matches. The rest of the file covers the other two strategies
  (`replace` collapses a value, `mask` keeps its last four characters),
  `--redact-salt-env` and what it costs, the folded key glob that now catches
  `X-API-Key`, a stray non-JSON-RPC object whose credential is redacted because its
  keys survive, and the same pack supplied through the pytest marker. One test records
  with `--redact-profile team-baseline` and then passes `lint --require-redaction
  team-baseline` — the check the pre-commit redaction hook runs on every staged
  cassette, and the positive half of the refusal in `test_lint_v4.py`.
- **`test_lint_v4.py`** — lints `cassettes/surfaces.mcp.json`, which hides injection
  phrasing in a schema property description (R006), a tool named `еcho` with a
  Cyrillic first letter (R007), and a deploy key in result text (R005, which prints six
  characters of it at most). All three are warnings: exit 0, or exit 4 under
  `--fail-on warning`. `--require-redaction team-baseline` exits 4 because the cassette
  has no manifest. A pack can also aim at the surfaces v4 opened — `surfaces = ["name"]`
  finds the lookalike where the default pair never looks — and a typo in
  `--select`/`--ignore` now exits 2 instead of quietly selecting nothing.
- **`test_claims.py`** — while one `mode="all"` session records, a second one on the
  same path raises `CassetteError` naming the holder, and the CLI exits `6` with the
  same message; `--force` takes the claim with a warning. A `once` session does not
  fail: it waits for the claim, resolves again, and replays the cassette the writer
  just produced — the `pytest -n auto` case, where one worker records and the rest
  replay. Replay sessions never claim, so two can share the golden cassette.
- **`test_async_door.py`** — `use_cassette_async` serves the committed HTTP cassette as a
  task in the caller's event loop, under both asyncio and trio. The sync door refuses
  to run inside a loop and names the async one.
- **`test_example_matchers.py`** — the recorded agent read three files in one call. Here the
  agent asks for two of them, one by its full path, and gets the answer the real server would
  give, put together from the recorded ones. The memory server's matcher does the same for
  entries and the relations between them. Check a matcher without its server:

  ```bash
  mcp-cassette check-matcher examples/cassettes/files.mcp.json \
    --matcher examples/matchers/server_filesystem.py   # 6 same, 0 differ: exit 0
  ```

  How to write your own:
  [HT-12](../docs/guide/how-to/HT-12-write-a-matcher.md).

## Gate cassettes in CI and at commit time

`ci/cassettes.yml` is a workflow using the packaged Action: on each pull request it
lints the changed cassettes against their merge-base copies and diffs tool surfaces.
`ci/pre-commit-config.yaml` installs the `mcp-cassette-lint` and
`mcp-cassette-redaction-check` hooks, which refuse a commit whose cassette lacks the
named redaction profile. Record such a cassette with:

```bash
mcp-cassette record --cassette demo.mcp.json --pii-pack examples/pii-pack.toml \
  --redact-profile team-baseline -- python examples/echo_server.py
mcp-cassette lint demo.mcp.json --require-redaction team-baseline   # exit 0
```

Both files are templates to copy, not something this repo runs. The walkthroughs are
[OP-03](../docs/guide/operations/OP-03-ci.md) and
[OP-07](../docs/guide/operations/OP-07-pre-commit.md).

## Try it by hand (the CLI)

`record` is a transparent proxy: it spawns the real server after `--` and forwards
whatever arrives on its own stdin. So to record something you have to *drive it* — send
JSON-RPC requests in, exactly as a real MCP client would. The easiest way by hand is to
pipe newline-delimited requests into the proxy's stdin:

Replay is a server, not a player — it answers requests from the cassette but emits nothing on its own, so `serve` needs the same piped requests to have anything to respond to; the pipe stands in for the client.

The commands below say `mcp-cassette` bare. From a clone, run them as `uv run
mcp-cassette ...` — the CLI lives in the project virtualenv, not on `PATH`, and a bare
`mcp-cassette` either fails with `command not found` or silently picks up a *different*
mcp-cassette that happens to be on your `PATH`.

**What these write, before you run them.** `record` writes the `--cassette` path you name
(here `demo.mcp.json`) and a `<cassette>.partial` sidecar while it runs, removed on a clean
finish — *undo:* delete that file. If the cassette already exists, `record` warns and names
the replacement *before* touching it, so you can copy the old one first. `inspect` and
`serve` write nothing at all; they only read. Nothing here touches the repo's committed
cassettes under `cassettes/` unless you name one explicitly. Full table in
[OP-04.2](../docs/guide/operations/OP-04-cli-reference.md#op-042-record).

```bash
# record a live session — pipe requests in so there is actually traffic to capture
printf '%s\n' \
  '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"cli","version":"1.0"}}}' \
  '{"jsonrpc":"2.0","method":"notifications/initialized"}' \
  '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"add","arguments":{"a":2,"b":3}}}' \
  | mcp-cassette record --cassette demo.mcp.json -- python examples/echo_server.py

# inspect what was captured
mcp-cassette inspect demo.mcp.json

# replay it as a drop-in mock server (no subprocess, no randomness).
# same trick to send it a request — replay answers from the cassette, offline:
printf '%s\n' \
  '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"cli","version":"1.0"}}}' \
  '{"jsonrpc":"2.0","method":"notifications/initialized"}' \
  '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"add","arguments":{"a":2,"b":3}}}' \
  | mcp-cassette serve demo.mcp.json
```

The same thing in Windows PowerShell — `printf` and `\` continuations aren't native, so
pipe an array of single-quoted lines instead (single quotes keep PowerShell from mangling
the `"` inside the JSON):

```powershell
# record a live session — each array element is sent as one line on the proxy's stdin
@(
  '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"cli","version":"1.0"}}}'
  '{"jsonrpc":"2.0","method":"notifications/initialized"}'
  '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"add","arguments":{"a":2,"b":3}}}'
) | mcp-cassette record --cassette demo.mcp.json -- python examples/echo_server.py

# inspect what was captured
mcp-cassette inspect demo.mcp.json

# replay it offline; same array trick to drive it
@(
  '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"cli","version":"1.0"}}}'
  '{"jsonrpc":"2.0","method":"notifications/initialized"}'
  '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"add","arguments":{"a":2,"b":3}}}'
) | mcp-cassette serve demo.mcp.json
```

Piping closes stdin at EOF, which cleanly ends the session. In a real test the client is
your agent, not `printf` — the fixture just hands it `mcp-cassette record ... -- <server>`
(or `mcp-cassette serve <cassette>`) as the server command and the agent drives it.

**In a narrow terminal, use this instead.** The JSON-RPC lines above run to 156
characters, and they are one command joined by `\` continuations. At 80 columns
they are cut mid-value — the trailing backslash included, so the command looks
broken rather than continued. The bundled `mcp_client.py` builds the same three
messages for you. Run it **from the `examples/` directory**, so the import
resolves:

```bash
python -c "
from mcp_client import initialize, tool_call, run
cmd = ['uv', 'run', 'mcp-cassette', 'record',
       '--cassette', 'demo.mcp.json',
       '--', 'python', 'echo_server.py']
for obj in run(cmd, [*initialize(), tool_call(2, 'add', {'a': 2, 'b': 3})]):
    print(obj)
"

uv run mcp-cassette inspect demo.mcp.json

# replay: same client, same messages, no server command to launch
python -c "
from mcp_client import initialize, tool_call, run
cmd = ['uv', 'run', 'mcp-cassette', 'serve', 'demo.mcp.json']
for obj in run(cmd, [*initialize(), tool_call(2, 'add', {'a': 2, 'b': 3})]):
    print(obj)
"
```

Every line above fits inside 80 columns, and it records the identical 5-message
cassette. It is the same style the HTTP recipes below use.

### Over HTTP

The HTTP flavors take a URL instead of a command, and *serve* one instead of speaking
stdio — so unlike the pipes above, driving them by hand takes an HTTP client. The
bundled `mcp_http_client.py` is exactly that. Run everything below **from the
`examples/` directory** so the `python -c` imports resolve; on Windows, run each
`&`-backgrounded command in its own terminal instead (the snippets themselves work
unchanged).

**Record.** Start the "remote" server, put the recording proxy in front of it, and
send a session *through the proxy*. `--port` pins the proxy's port so the client
knows where to go; `--max-idle 30` finalizes the cassette and exits the proxy after
thirty quiet seconds, so no Ctrl+C is needed — just don't dawdle before sending
traffic, or raise the value:

```bash
python echo_http_server.py --port 8901 &                   # the "remote" server

mcp-cassette record --cassette demo-http.mcp.json \
  --url http://127.0.0.1:8901/mcp --port 8902 --max-idle 30 &
# -> mcp-cassette: recording at http://127.0.0.1:8902/mcp -> point the agent there

# simulate the agent: a scripted session against the PROXY (8902), not the server
python -c "
from mcp_client import initialize, tool_call
from mcp_http_client import run
for obj in run('http://127.0.0.1:8902/mcp',
               [*initialize(), tool_call(2, 'add', {'a': 2, 'b': 3})]):
    print(obj)
"

# ~30 idle seconds later the proxy exits and writes the cassette
mcp-cassette inspect demo-http.mcp.json
```

**Replay.** Kill the real server (`kill %1`) — replay never contacts it. `serve`
infers the transport from the cassette and stands up a local mock HTTP server;
drive it with the *same* client at the *same* URL, offline:

```bash
mcp-cassette serve demo-http.mcp.json --port 8902 &
# -> mcp-cassette: replaying at http://127.0.0.1:8902/mcp

python -c "
from mcp_client import initialize, tool_call
from mcp_http_client import run
for obj in run('http://127.0.0.1:8902/mcp',
               [*initialize(), tool_call(2, 'add', {'a': 2, 'b': 3})]):
    print(obj)
"

kill %2    # replay serves until interrupted; stop it when done
```

What a client has to get right (`mcp_http_client.py` does all of this, ~20 lines):

- POST each JSON-RPC object to `/mcp` with `Content-Type: application/json` and
  `Accept: application/json, text/event-stream`.
- Capture the `Mcp-Session-Id` header from the `initialize` response and echo it on
  every later request — per the Streamable HTTP spec the replay server answers `404`
  without it.
- Requests get a JSON body back; notifications and client responses get a bodyless
  `202`.

The same handshake in raw `curl`, to see the session mechanics on the wire:

```bash
curl -si http://127.0.0.1:8902/mcp \
  -H 'content-type: application/json' \
  -H 'accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"curl","version":"1.0"}}}'
# note the mcp-session-id response header; every later request must send it back:
#   -H 'mcp-session-id: <value from above>'
```

## Linting your cassettes

Recorded tool descriptions and results are third-party content headed for a model's
context window; `lint` scans them for known injection smells before they get there.
`cassettes/tools.mcp.json` is a clean `tools/list` recording;
`cassettes/injected.mcp.json` is a copy with one tool description deliberately
poisoned — exactly the artifact rules R001 (injection) and R002 (the "rug pull" drift
vs a baseline) exist to catch:

```bash
mcp-cassette lint examples/cassettes/tools.mcp.json        # clean: exit 0
mcp-cassette lint examples/cassettes/injected.mcp.json     # 3 x R001 (error): exit 4

# drift detection: yesterday's recording as the baseline for today's
mcp-cassette lint examples/cassettes/injected.mcp.json \
  --baseline examples/cassettes/tools.mcp.json             # + R002 with a unified diff

mcp-cassette lint examples/cassettes/injected.mcp.json --format json   # for CI

# your own rules, declaratively — packs extend the bundled set, never replace it.
# tools-v2's description exfiltrates a .env file, which is what P001 in the pack matches:
mcp-cassette lint examples/cassettes/tools-v2.mcp.json --pattern-pack examples/lint-pack.toml
# -> P001 (from the pack) + 3 x R001 (bundled), exit 4
```

`tools-v2.mcp.json` is the same server one version later — poisoned description *and* a
new `callback_url` parameter — so it exercises the two-step gate end to end:

```bash
mcp-cassette lint examples/cassettes/tools.mcp.json         # exit 0
mcp-cassette lint examples/cassettes/tools-v2.mcp.json      # 3 x R001: exit 4
mcp-cassette diff examples/cassettes/tools.mcp.json \
                  examples/cassettes/tools-v2.mcp.json --tools-only   # exit 5
```

The schema change carries no suspicious wording, so only `diff` catches it — which is why
both steps exist. To wire them into a pipeline, see
[OP-03.3.3](../docs/guide/operations/OP-03-ci.md#op-0333-wiring-it-yourself). To compare a
cassette with the running server, see
[HT-09. Catch a server that changed under you](../docs/guide/how-to/HT-09-gate-a-drifting-server.md).

Each finding carries a JSON-pointer locator into the cassette (open it and jump
there). Exit `0` means no error-severity findings — warnings (R003 to R007) alone don't
fail the run. These are heuristic pattern rules, not a guarantee.

Exit `0` can also mean there was nothing to scan. The pattern rules read tool definitions
from `tools/list` responses (names, descriptions, `inputSchema` descriptions and enum
values) and text from `tools/call` results; only R005 reads every string — so the
[golden cassette](#the-golden-cassette), which holds two `tools/call`s and no
`tools/list`, can never produce an R001 no matter what the server said. A clean lint
means "nothing matched" or "nothing to match"; `mcp-cassette inspect <cassette>` tells
you which of the two it was. The full ceiling is in
[HT-08.4](../docs/guide/how-to/HT-08-lint-pattern-packs.md#ht-084-behaviour-shared-by-both-doors).

To regenerate the trio: record `tools.mcp.json` with the pipe trick above (send
`{"jsonrpc":"2.0","id":2,"method":"tools/list"}` as the third line), then copy it twice.
`injected.mcp.json` plants something suspicious in `echo`'s `description`;
`tools-v2.mcp.json` does that *and* adds a `callback_url` property to `echo`'s
`inputSchema`, which is the half no wording can betray.

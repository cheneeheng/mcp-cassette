# HT-12. Write a matcher for your server

[← Guide index](../index.md)

- **When:** a replay misses although the recording holds the data, because the agent asked
  for it in another way. Also when you used `ordering` or `ignore_params` before 0.6.0
  ([HT-12.8](#ht-128-what-breaks-for-a-user-of-050)).
- **Version:** from 0.6.0. In 0.5.0 the marker ignores `matcher=` without an error.
- **Prerequisites:** a cassette with a few runs in it, and the report of the failed replay.

A **matcher** is one Python function in a file of yours. For each request of a replay it
decides which recorded answer the request gets. It can pick a recorded answer, build one from
several recorded answers, or say that there is none.

Without a matcher, replay compares exactly. A request gets the first recorded answer to an
equal request that is not used up yet. Different requests may come in any order. The same
request sent twice gets its two recorded answers in recorded order, and a third time it is a
miss. If that is enough, you need nothing from this page.

## HT-12.1 First see whether more runs are enough

A matcher can only give back what was recorded. Look at what the report says is missing:

| The agent asked for | Do this |
|---|---|
| something no run ever asked for, such as a new file or a new search | Collect another run, below. No matcher can know the answer. |
| the same things in another order, in other groups, or under another name, such as a full path in place of a short one | Write a matcher. |
| the same thing with a value that is new on every run, such as a request id | Write a matcher that leaves the value out ([HT-12.5](#ht-125-three-short-matchers)). |

Collecting replays what is known and asks the real server for the rest, which it adds to the
cassette. It needs the server and its credentials:

```
MCP_CASSETTE_MODE=new_episodes uv run pytest tests/test_agent.py::test_agent
```

A matcher needs this too. It learns how the server answers from the recorded calls, and with
one run there is often no second call to compare with. Collect a few runs first.

## HT-12.2 Write it, or let a coding agent write it

1. Give a coding agent [the prompt](HT-12-matcher-prompt.md), the cassette and the report of
   the failed replay. It writes the file. By hand it is the same work: search the cassette
   for the tool's name and read the answers under `payload.result`.

2. Read the file. The names it may use and what it may return are in
   [the contract](HT-12-matcher-prompt.md#the-contract), which is part of the prompt.

3. Check it against the recording ([HT-12.4](#ht-124-check-it-against-the-recording)).

4. Name it in the test. A relative path counts from pytest's root folder:

   ```python
   @pytest.mark.mcp_cassette(matcher="tests/matchers/files.py")
   def test_agent(mcp_cassette):
       ...
   ```

   From a library door it is `MatchConfig(matcher="matchers/files.py")`, and on the command
   line `mcp-cassette serve CASSETTE --matcher matchers/files.py`. There a relative path
   counts from the current folder.

**Verify:** the test passes with `MCP_CASSETTE_MODE=none`. Its output, which pytest shows
with `-rP`, names each answer that was not an exact match:

```
mcp-cassette: 1 answer by files.py: read_multiple_files {"paths":["C.md","A.md"]} (built)
```

**If it fails:** the reason stands beside the miss. `UNDERSTANDS does not list its argument
head` means the agent used an argument your matcher does not handle: collect another run, or
handle the argument and add it. An error in your own code is a miss too, with its traceback.

> **Note:** one matcher for a whole module is `pytestmark = pytest.mark.mcp_cassette(matcher=...)`.
> Only the marker closest to a test counts, so a test with a marker of its own, such as
> `cassette=`, has to repeat `matcher=`. Otherwise it replays with exact comparing.

## HT-12.3 Two worked examples

Both files are in [`examples/matchers/`](../../../examples/matchers/), with a recording of the
real server beside them in `examples/cassettes/`. They are made for one server version each.
Copy one into your tests and check it against your own recording: they are examples, not a
supported part of the package.

### A file server: the same files in other groups

[`server_filesystem.py`](../../../examples/matchers/server_filesystem.py) is for
`@modelcontextprotocol/server-filesystem` 2.6.0.

1. While recording, the agent read `orders/1002.md`, `products/shelf-fjord.md` and
   `README.md` in one call. Now it asks for the last two only, and replay stops:

   ```
   mcp-cassette: 1 unmatched request(s):
     - tools/call params={"arguments":{"paths":["products/shelf-fjord.md","README.md"]},"name":"read_multiple_files"}
   ```

2. In the recording, each file of such an answer stands under its path, with a line `---`
   between two files. So the matcher cuts the answers into files and puts the asked ones
   together. `README.md` and `/srv/shop/README.md` are the same file.

3. With the matcher the same call is answered. A file nobody read stays a miss, with the
   matcher's reason: `team.md was never recorded`.

### A memory server: what the request does not show

[`server_memory.py`](../../../examples/matchers/server_memory.py) is for
`@modelcontextprotocol/server-memory` 2.2.4. Its tool `open_nodes` gives entries by name.

1. The agent opens two entries together that it opened one by one before. The matcher collects
   the recorded entries by name.

2. The answers also hold relations between entries, and nothing in the request tells which.
   Suppose the first version returns none. `check-matcher` shows it:

   ```
   differs    message 11  open_nodes {"names":["order-1002","shelf-fjord"]}
       -    "relations": [
       -      {
       -        "from": "order-1002",
       -        "relationType": "is for",
       -        "to": "shelf-fjord"
       -      },
       -      {
       -        "from": "shelf-fjord",
       -        "relationType": "is ordered by",
       -        "to": "back-office"
       -      }
       -    ]
       +    "relations": []
   ```

3. `back-office` was not asked for, so the server gives every relation that touches an asked
   entry. With that rule the answers come out the same.

4. A new search stays a miss on purpose. An entry that was never recorded could belong in its
   answer, and nothing in the recording would tell. Collect another run for it.

## HT-12.4 Check it against the recording

`check-matcher` needs neither the server nor the agent. It hides each recorded tool call the
matcher covers, asks the matcher for it, and compares. Runnable from a clone:

```
mcp-cassette check-matcher examples/cassettes/files.mcp.json --matcher examples/matchers/server_filesystem.py
```

The last lines of its output:

```
no answer  message 21  read_multiple_files {"paths":["orders/1002.md","products/shelf-fjord.md","README.md"]}
    products/shelf-fjord.md was never recorded
9 tool calls, 8 covered: 6 same, 0 differ, 2 no answer, 0 failed
1 not covered: directory_tree
```

| Verdict | Meaning |
|---|---|
| `same` | Equal to the recorded answer. |
| `differs` | Shown with a diff. Another order counts as different, because mcp-cassette cannot know what an order means to your server. You judge. |
| `no answer` | The other calls do not hold enough, with the matcher's reason. |
| `failed` | The matcher raised an error, or returned something that is no answer. |

Exit `0` means no difference, `5` at least one, and `2` that a call failed or a file cannot
be used.

It has two limits:

- It needs a recording from several runs. With one run most calls have `no answer`, and
  nothing is compared.
- It does not find a matcher that answers when it should not. One that silently leaves out a
  file nobody recorded gets the same counts as a right one. The habit that prevents it: give
  no answer as soon as one piece is missing.

## HT-12.5 Three short matchers

These do what the settings of 0.5.0 did.

The recorded order counts, as `ordering="strict"` did:

```python
# strict: the recorded order counts
def match(request, recorded):
    due = next((call for call in recorded if not call.used), None)
    return due if due and due.key == request.key else None
```

Any recorded answer, as often as asked, as `ordering="none"` did:

```python
# none: any recorded answer, as often as asked
def match(request, recorded):
    return next((call for call in recorded if call.key == request.key), None)
```

One argument left out, as `ignore_params=["/params/arguments/id"]` did. It names the one tool
that has the argument, with all arguments of that tool:

```python
# ignore one argument of one tool
import json

from mcp_cassette import exact

UNDERSTANDS = {"create_ticket": {"title", "urgent", "id"}}


def match(request, recorded):
    if request.tool != "create_ticket":
        return exact(request, recorded)
    for call in recorded:
        if call.tool == "create_ticket" and not call.used:
            if without_id(call) == without_id(request):
                return call
    return None


def without_id(call):
    rest = {name: value for name, value in call.arguments.items() if name != "id"}
    return json.dumps(rest, sort_keys=True)
```

Trace ids in `params._meta` need no matcher. They are left out of every comparison.

## HT-12.6 What a matcher should not do

- Do not build answers for a tool that changes something, such as one that writes a file or
  sends a mail. A built answer says "done" for a call that no server ever saw.
- Do not build answers from data that changes during a run. A matcher sees all recorded
  answers at once and cannot know which one is current. `exact` still gives them in recorded
  order. The two examples give no answer when one file or entry was recorded with two
  contents.
- Do not read files, the clock or the network. Replay is the same on every run only when
  `match` uses nothing but what it is given.

While collecting (`new_episodes`), a recorded answer picked by the matcher is given, but a
built one is not: the real server is there, so it answers and its answer is recorded. While
recording, no matcher runs.

## HT-12.7 Whose code runs, and what gets printed

- A matcher runs only when a test, `MatchConfig` or `--matcher` names it. A cassette cannot
  name one, so opening a stranger's cassette runs nothing. Running somebody else's tests runs
  their matcher, as it runs their tests.
- The file may be loaded more than once, so it should only define things. What it prints goes
  to stderr over stdio, because stdout is the line to the agent.
- The line of a built answer shows the arguments of the live request, on passing runs too.
  Values under the default key names, such as `api_token`, print as `REDACTED`. A rule you
  gave with `record --redact "*pin*"` is not stored in the cassette, so replay cannot apply
  it, and that argument prints as it was sent. Leave such lines out of public logs.

## HT-12.8 What breaks for a user of 0.5.0

The comparing settings are gone, with no transition. Using one is an error, never ignored.

| In 0.5.0 | From 0.6.0 |
|---|---|
| `@pytest.mark.mcp_cassette(ordering="strict")` | The test fails at setup. Use the first matcher of [HT-12.5](#ht-125-three-short-matchers) and `matcher="tests/matchers/strict.py"`. |
| `@pytest.mark.mcp_cassette(ignore_params=["/params/arguments/id"])` | The test fails at setup. Use the third matcher of HT-12.5. When many tools share the field, list each of them with all its arguments. |
| `mcp-cassette serve rec.mcp.json --ordering none` or `--ignore-param /params/arguments/id` | Exit `2`, `unrecognized arguments`. Use `--matcher FILE`. |
| `use_cassette("rec.mcp.json", match=MatchConfig(ordering="none"))` | `ValidationError`. Use `MatchConfig(matcher="any_time.py")`. |
| `MatchConfig(match_on=["method"])` | `ValidationError`. Use a matcher that compares `request.method`, with every tool and all its arguments in `UNDERSTANDS`. |
| leaving out arguments nobody knows in advance, as `match_on=["method"]` or `ignore_params=["/params/arguments"]` did | Not possible any more. An argument that is not listed fails the test. |
| `@pytest.mark.mcp_cassette(casette="a.mcp.json")`, a typing mistake | Was ignored, now fails at setup and names the mistake. |
| `MatchConfig(on_unmached="error")`, a typing mistake | Was ignored, now a `ValidationError` that names the mistake. |

Two outputs look different. The comparison of a miss shows every field that differs, also one
that `ignore_params` hid. A run with a matcher prints each answer that is not exact, also when
it passes.

Nothing else changes: every recording, every test that sets none of these, `on_unmatched`,
`rewrite_protocol_version`, faults, pacing, exit codes, `diff`, `lint` and `check`.

## HT-12.9 Related

- [HT-12. The prompt that writes a matcher](HT-12-matcher-prompt.md), with the contract.
- [OP-05. Runbook: replay misses](../operations/OP-05-runbook-replay-misses.md): how to read
  the report of a miss.
- [OP-04.8 `check-matcher`](../operations/OP-04-cli-reference.md#op-048-check-matcher).

---

[← HT-11 Detect secrets that got through](HT-11-detect-secrets.md) · [Guide index](../index.md)

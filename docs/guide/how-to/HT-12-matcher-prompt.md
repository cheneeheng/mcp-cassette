# HT-12. The prompt that writes a matcher

[← Guide index](../index.md) · [HT-12 Write a matcher for your server](HT-12-write-a-matcher.md)

Give this prompt to a coding agent together with the recording and the report of the failed
replay. The agent needs mcp-cassette installed, and nothing else from this repository.

1. Replace RECORDING with the path of the cassette and FILE with the path of the matcher to
   write, such as `tests/matchers/files.py`.
2. Paste the report of the failed replay below the prompt.
3. Copy everything from "The prompt" to the end of this page.

**Verify:** run `mcp-cassette check-matcher RECORDING --matcher FILE` yourself and read the
file before you use it. What the command can and cannot find is in
[HT-12.4](HT-12-write-a-matcher.md#ht-124-check-it-against-the-recording).

---

## The prompt

Write a matcher for one MCP server, so that a recording of it keeps answering when an agent
asks for the same things in another way.

You get: the recording RECORDING (`*.mcp.json`), the report of the failed replay, and the
file to write, FILE. Do not start the server, use the network or change the recording.

1. Read the recording. It is JSON: `messages` holds each request (`kind: request`) and its
   answer (`kind: response`, same `msg_id`). The answer to `tools/list` describes the tools
   and their arguments.
2. For the tool in the report, find how its answers are made: which piece belongs to which
   argument, what stands between pieces, which arguments mean the same. Name two recorded
   calls that show it. What no recorded call shows, write down as unknown.
3. Write FILE by the contract below. Try `exact` first. Cover only tools that change nothing
   on the server. List in `UNDERSTANDS` every tool you build from and only arguments you
   handle: a recorded call with another argument has no `result` for you, because its answer
   may be cut. When one piece was never recorded, return a text that names it. Never guess
   and never leave a piece out. Return every key the recorded results have, such as `content`
   and `structuredContent`. Use the standard library only, no files, clock or network. Name
   the server and its version, from the recording's `server_info`, in the first line.
4. Run `mcp-cassette check-matcher RECORDING --matcher FILE`. For each `differs`, correct how
   the answer is made. Never write a recorded value into the matcher to make a call come out
   the same.
5. Report: the tools covered, the counts of the last run, each unknown, and whether more runs
   should be collected.

## The contract

A matcher is a Python file with one function and one name:

```python
UNDERSTANDS = {"read_multiple_files": {"paths"}}  # only for answers that are not exact


def match(request, recorded): ...
```

`match` is asked for every request except `initialize`, also for ones such as `tools/list`.
`exact(request, recorded)`, imported from `mcp_cassette`, is what replay does without a
matcher: it returns the first unused recorded call that is equal to the request, or `None`.

| Name | What it is |
|---|---|
| `UNDERSTANDS` | A dict from a tool's name to the set of its arguments that the matcher handles. Needed for every tool that gets an answer which is not exact, and for every tool such an answer is built from. A request with an argument that is not listed is a miss. For a request that is no tool call, the method stands for the tool and the params for the arguments. |
| `request.method`, `request.params` | The request, without `_meta`. |
| `request.tool`, `request.arguments` | For a tool call its name and arguments, else `None` and `{}`. |
| `request.key` | Method and params as one text. Equal keys mean equal requests. |
| `recorded` | Every recorded request except `initialize`, in recorded order. Each has the same five names, and the two below. |
| `call.result` | The `result` object of its recorded answer. `None` when the server gave no answer or an error (`isError` too), and when `UNDERSTANDS` does not cover this call. |
| `call.used` | Whether this replay already gave out its answer. |

| `match` returns | Replay does |
|---|---|
| a call from `recorded` | Gives its recorded answer, errors included, and marks it used. |
| a `dict` | Gives it as the `result` object. No recorded call is used up. |
| `None` | Reports a miss. |
| a text | Reports a miss with this text as the reason, such as `"ticket-90 was never recorded"`. |

A built `result` needs every key that the recorded results of that tool have. Many servers
send the same data twice, as `content` and as `structuredContent`, and a client may read
either. An example for a made-up ticket server:

```python
# build an answer from recorded ones
import json

from mcp_cassette import exact

UNDERSTANDS = {"get_tickets": {"ids"}}


def match(request, recorded):
    found = exact(request, recorded)
    if found or request.tool != "get_tickets":
        return found
    known = {}
    for call in recorded:
        if call.tool == "get_tickets" and call.result:
            for ticket in call.result["structuredContent"]["tickets"]:
                known[ticket["id"]] = ticket
    asked = request.arguments["ids"]
    missing = [number for number in asked if number not in known]
    if missing:
        return f"never recorded: {missing}"
    data = {"tickets": [known[number] for number in asked]}
    text = {"type": "text", "text": json.dumps(data)}
    return {"content": [text], "structuredContent": data}
```

The matcher gets fresh copies for each request, so it cannot change the recording. Compare
with `key` or with `json.dumps(..., sort_keys=True)` where the type counts: these keep `1`,
`1.0` and `true` apart, which Python's `==` does not.

An argument that was redacted by its name (`*token*`, `*secret*`, `*password*`, `*api_key*`
and the like, and those given with `record --redact`) holds `REDACTED` in the recording and
the live value in the request, so the two never compare equal. Leave such an argument out of
the comparison, as `id` here:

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

# OP-05. Runbook: replay misses and failed recordings

[← Guide index](../index.md)

**Audience:** operators. The two incidents that actually happen.

## OP-05.1 Incident 1 — replay had unmatched requests

**Detection.** A test fails at teardown with a divergence report first, then the list of
misses:

```
CassetteError: replay diverged at step 2: tools/call: no recorded call matches
--- recorded
+++ new
@@ -1,6 +1,6 @@
 {
   "arguments": {
-    "text": "hello cassette"
+    "text": "hello, changed prompt"
   },
   "name": "echo"
 }
replay had 1 unmatched request(s):
  - tools/call params=<digest>
Re-record with MCP_CASSETTE_MODE=all or delete <cassette path>.
```

Out of pytest, `serve` prints the same block to stderr and exits `3`. By default replay
stops at that first miss, so there is one; with `on_unmatched="error"` it keeps serving and
lists every miss after the block.

**Impact.** Test-only. Nothing was written; the cassette is untouched.

### OP-05.1.1 Diagnosis

0. Read the divergence report. `step N` counts the agent's requests from `initialize` as
   step 1. The diff is recorded call (`-`) against new call (`+`), as matching sees them:
   `params._meta` is already dropped. The recorded call is the first unused one of the same
   method, so it can be another tool's call when the agent changed its order. With a
   matcher, its reason stands under the diff. If the report says `the recording has no calls left`, the
   agent made more calls than were recorded (remediation A). If it says `has no recorded
   response`, the recording was cut short (Incident 2).

1. Confirm what the cassette actually contains.

   ```
   uv run mcp-cassette inspect tests/cassettes/test_agent/test_agent.mcp.json
   ```

   If the missed method has count `0`, the agent is making a call that was never
   recorded — go to remediation A.

2. If the method *is* present, the mismatch is in the params. Check whether anything
   volatile is in the request: a UUID, a timestamp, a nonce, a temp-directory path. Go to
   remediation B.

3. Search the cassette for what the agent asked for. If it is there, only asked for in
   another way (two files in one call instead of two calls, a full path instead of a short
   one), go to remediation B. If it is not there, go to remediation A.

   The order of *different* calls is never the reason: they may come in any order. The same
   call sent more often than it was recorded misses, and that is remediation A.

### OP-05.1.2 Remediation

**A — the interaction was never recorded.** Extend the cassette instead of rebuilding it:

```
MCP_CASSETTE_MODE=new_episodes uv run pytest tests/test_agent.py::test_agent
```

Known interactions replay; misses go to the real server and are appended. Requires
credentials and network. Review the appended messages before committing.

**B — a volatile field, or the same data asked for in another way.** Write a matcher, a small
Python file that decides which recorded answer such a request gets, and name it in the marker:

```python
@pytest.mark.mcp_cassette(matcher="tests/matchers/github.py")
def test_agent(mcp_cassette):
    ...
```

[HT-12. Write a matcher for your server](../how-to/HT-12-write-a-matcher.md) has short ones to
copy and a prompt with which a coding agent writes one. Re-run; the miss should be gone.

**Last resort — re-record.** Only when the server's behaviour genuinely changed:

> **Warning:** this overwrites the cassette. Commit or stash first; the previous
> recording is recoverable only from git.

```
rm tests/cassettes/test_agent/test_agent.mcp.json
uv run pytest tests/test_agent.py::test_agent
```

### OP-05.1.3 Verification

```
MCP_CASSETTE_MODE=none uv run pytest tests/test_agent.py::test_agent
```

Passes offline, with no upstream credentials in the environment.

## OP-05.2 Incident 2 — a recording produced nothing or died mid-run

**Detection.** One of:

```
CassetteError: recording captured zero messages — agent never spoke to the proxied
server. Is the command wired in? (cassette: <path>)
```

```
CassetteError: recording failed: <upstream error>
```

or the recording process was killed and no cassette file exists.

**Impact.** No cassette written. On a killed run, a `<cassette>.partial` sidecar may hold
everything up to the last checkpoint.

### OP-05.2.1 Diagnosis and remediation

1. **Zero messages.** The agent never launched the command the fixture handed it. Print
   the command in the test and confirm it reaches the agent's MCP server configuration
   verbatim:

   ```python
   cmd = mcp_cassette.server_command(["python", "tools/server.py"])
   print(cmd)   # must be the list your agent actually launches
   ```

   The first element is `sys.executable` and the command runs
   `-m mcp_cassette record ... -- <your command>`. If your agent config takes a single
   string, join it correctly; if it takes `command` plus `args`, split at index 0.

2. **Recording failed at first contact (HTTP).** The proxy could not reach the upstream
   URL. Verify the endpoint and credentials from the same machine, then re-run.

3. **Killed mid-recording.** Recover the tail from the checkpoint sidecar:

   ```
   uv run mcp-cassette inspect tests/cassettes/test_agent/test_agent.mcp.json.partial
   ```

   If the content is complete enough, promote it:

   ```
   mv tests/cassettes/test_agent/test_agent.mcp.json.partial \
      tests/cassettes/test_agent/test_agent.mcp.json
   ```

   The sidecar holds everything up to the last checkpoint (default every 5 seconds). It
   is a valid cassette. It is never written to the cassette path automatically, because
   `once` mode decides record-vs-replay by that file's existence and a truncated file
   there would silently replay as a finished recording.

4. **Unattended runs that never end.** `record` finishes on client EOF or on a signal. If
   nobody is there to interrupt an HTTP recording (`--url`), add `--max-idle SECONDS`. A
   stdio recording has no such flag: make the client close its stdin.

### OP-05.2.2 Verification

```
uv run mcp-cassette inspect <cassette>
```

Message count is non-zero and the per-method breakdown matches what the test should have
done. Then re-run the test in `none` mode; it must pass offline.

## OP-05.3 Escalation

If replay misses persist with no cassette diff and no code diff, or `serve` exits `2` on
a cassette that previously loaded, or you hit
`cassette format_version N is newer than supported M`, that is a library-level problem.
Upgrade mcp-cassette first; if it persists, file the cassette, the command, and the exact
error at
[github.com/cheneeheng/mcp-cassette](https://github.com/cheneeheng/mcp-cassette).

---

[← OP-04 CLI reference](OP-04-cli-reference.md) · [Guide index](../index.md) · [OP-06 Parallel test runs →](OP-06-parallel-test-runs.md)

# The reference server's add: the same two numbers swapped give the same sum
from mcp_cassette import exact

UNDERSTANDS = {"add": {"a", "b"}}


def match(request, recorded):
    found = exact(request, recorded)
    if found or request.tool != "add":
        return found
    asked = request.arguments
    for call in recorded:
        if call.tool == "add" and call.result:
            if call.arguments == {"a": asked["b"], "b": asked["a"]}:
                return dict(call.result)
    return f"{asked['a']} and {asked['b']} were never recorded"

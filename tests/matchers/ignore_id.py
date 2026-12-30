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

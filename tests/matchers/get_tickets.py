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

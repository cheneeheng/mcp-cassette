# For @modelcontextprotocol/server-memory 2.2.4. Another version may answer in another
# way: run `mcp-cassette check-matcher` on your own recording.
"""Gives recorded entries back, however the agent groups them in `open_nodes`.

An answer holds the entries asked for, and every relation that touches one of them, in
the order of the server's file. Entries come from the recorded `open_nodes` and
`search_nodes` answers. A new search stays a miss: an entry that was never recorded
could belong in its answer, and nothing in the recording would tell.
"""

import json
from graphlib import CycleError, TopologicalSorter

from mcp_cassette import exact

UNDERSTANDS = {
    "open_nodes": {"names"},
    "search_nodes": {"query"},  # only read from
}


def match(request, recorded):
    found = exact(request, recorded)
    if found or request.tool != "open_nodes":
        return found

    known = {}  # name: its entry, or None when the server had none, and its relations
    relations = {}
    entity_orders, relation_orders = [], []
    for call in recorded:
        if call.tool not in UNDERSTANDS or not call.result:
            continue
        graph = call.result["structuredContent"]
        linked = {json.dumps(link): link for link in graph["relations"]}
        seen = {entry["name"]: entry for entry in graph["entities"]}
        for name in call.arguments.get("names", []):
            seen.setdefault(name, None)
        for name, entry in seen.items():
            touching = {
                text
                for text, link in linked.items()
                if entry and name in (link["from"], link["to"])
            }
            if known.setdefault(name, (entry, touching)) != (entry, touching):
                return f"{name} was recorded in two states"
        relations |= linked
        entity_orders.append([entry["name"] for entry in graph["entities"]])
        relation_orders.append(list(linked))

    asked = request.arguments["names"]
    missing = [name for name in asked if name not in known]
    if missing:
        return f"never recorded: {', '.join(missing)}"
    touching = set().union(*(known[name][1] for name in asked))
    try:
        answer = {
            "entities": [
                known[name][0]
                for name in in_order(entity_orders)
                if name in asked and known[name][0]
            ],
            "relations": [
                relations[text]
                for text in in_order(relation_orders)
                if text in touching
            ],
        }
    except CycleError:
        return "two recorded answers list the same entries in another order"
    text = json.dumps(answer, indent=2, ensure_ascii=False)
    return {"content": [{"type": "text", "text": text}], "structuredContent": answer}


def in_order(lists):
    """One order that keeps the order of every list."""
    sorter = TopologicalSorter()
    for names in lists:
        for before, name in zip([None, *names], names, strict=False):
            sorter.add(name, *([before] if before is not None else []))
    return sorter.static_order()

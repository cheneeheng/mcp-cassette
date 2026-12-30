# For @modelcontextprotocol/server-filesystem 2.6.0. Another version may answer in
# another way: run `mcp-cassette check-matcher` on your own recording.
"""Gives a file's recorded text back, however the agent asks for the file.

An agent that read `a.md` and `b.md` in one call while recording may read them one by
one on the next run, in another order, or by their full path. The answer to such a call
is put together from the recorded ones. A file nobody read stays a miss.
"""

import posixpath

from mcp_cassette import exact

READING = ("read_text_file", "read_file", "read_multiple_files")
UNDERSTANDS = {
    "read_text_file": {"path"},
    "read_file": {"path"},
    "read_multiple_files": {"paths"},
    "list_allowed_directories": set(),  # only read from, for the folder's full path
}


def match(request, recorded):
    found = exact(request, recorded)
    if found or request.tool not in READING:
        return found

    root = shared_folder(recorded)
    known = {}
    for call in recorded:
        for path, text in files_in(call):
            known.setdefault(place(path, root), set()).add(text)

    several = request.tool == "read_multiple_files"
    asked = request.arguments["paths"] if several else [request.arguments["path"]]
    texts = []
    for path in asked:
        contents = known.get(place(path, root), set())
        if len(contents) != 1:
            why = "recorded with two contents" if contents else "never recorded"
            return f"{path} was {why}"
        texts += contents
    if not asked:
        return None

    if several:
        answer = "\n---\n".join(
            f"{path}:\n{text}\n" for path, text in zip(asked, texts, strict=True)
        )
    else:
        answer = texts[0]
    return {
        "content": [{"type": "text", "text": answer}],
        "structuredContent": {"content": answer},
    }


def shared_folder(recorded):
    """The full path of the one folder the server shares, "" when it is not known."""
    for call in recorded:
        if call.tool == "list_allowed_directories" and call.result:
            _, *folders = call.result["structuredContent"]["content"].splitlines()
            return folders[0] if len(folders) == 1 else ""
    return ""


def place(path, root):
    """A path below the shared folder, whether it was asked for in full or not."""
    if "\\" in root:  # the server ran on Windows, where both signs divide a path
        path, root = path.replace("\\", "/"), root.replace("\\", "/")
    path = posixpath.normpath(path)
    return path.removeprefix(f"{root}/") if root else path


def files_in(call):
    """Each file of a recorded answer: its path as it was asked for, and its text."""
    if call.tool not in READING or not call.result:
        return
    rest = call.result["structuredContent"]["content"]
    if call.tool != "read_multiple_files":
        yield call.arguments["path"], rest
        return
    paths = call.arguments["paths"]
    for path, following in zip(paths, [*paths[1:], None], strict=True):
        part = rest
        if following is not None:
            border = f"\n---\n{following}:"
            if rest.count(border) != 1:
                return  # a file holds the border too, so where to cut is a guess
            part, _, rest = rest.partition(border)
            rest = f"{following}:{rest}"
        head = f"{path}:\n"
        if part.startswith(head):  # else the server says why it could not read it
            yield path, part.removeprefix(head).removesuffix("\n")

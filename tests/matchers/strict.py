# strict: the recorded order counts
def match(request, recorded):
    due = next((call for call in recorded if not call.used), None)
    return due if due and due.key == request.key else None

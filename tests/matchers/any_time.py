# none: any recorded answer, as often as asked
def match(request, recorded):
    return next((call for call in recorded if call.key == request.key), None)

def excerpt(body: str) -> str:
    line = " ".join(body.split())
    if len(line) > 80:
        return line[:80] + "…"
    return line or "—"

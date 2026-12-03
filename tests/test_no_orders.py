"""Acceptance: no order-placement code anywhere in the repo (also run in CI)."""
import re

from helpers import ROOT

# built from parts so this file does not match itself
FORBIDDEN = [r"/Order/" + x for x in ("place", "modify", "cancel")] + \
            [r"/Position/" + x for x in ("closeContract", "partialCloseContract")] + \
            [r"\.place_" + "(market|limit|stop|bracket)_order", r"\b" + "place_order" + r"\b"]


def test_no_order_code():
    hits = []
    for p in ROOT.rglob("*.py"):
        if any(part in (".git", "research") for part in p.parts) or p.name == "test_no_orders.py":
            continue
        txt = p.read_text(errors="ignore")
        for pat in FORBIDDEN:
            if re.search(pat, txt):
                hits.append(f"{p.relative_to(ROOT)}: {pat}")
    assert not hits, hits

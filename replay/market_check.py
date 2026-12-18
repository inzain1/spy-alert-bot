import json, sys
sys.path.insert(0, ".")
import market
raw = market.fetch_snapshots()
ch = market.changes(raw)
want = ["SPY", *market.BIG, *market.SECTORS]
print("missing:", [s for s in want if s not in ch])
print("line:", market.market_line(ch))
print(json.dumps(market.update_payload(ch, "TEST", {k: v[1] - 0.2 for k, v in ch.items()}), indent=1, ensure_ascii=False))

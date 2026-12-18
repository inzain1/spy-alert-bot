"""Recompute each past alert's fail close and failure time with the current rule (read-only)."""
import csv, datetime as dt, io, sys
sys.path.insert(0, ".")
import realtime, rt_signals
rows = list(csv.DictReader(open("alerts_log.csv")))
days = sorted({r["time_et"][:10] for r in rows if "T" in r.get("time_et", "")})
today = dt.datetime.now(realtime.ET).date().isoformat()
out = io.StringIO()
w = csv.DictWriter(out, fieldnames=["time_et", "kind", "direction", "side", "level", "by", "event", "at_et"])
w.writeheader()
for day in days:
    if day >= today:
        continue
    d0 = dt.date.fromisoformat(day)
    g = realtime.fetch_today(d0)
    prev = realtime.fetch_prev_day(d0)
    idx = {(t + dt.timedelta(minutes=1)).isoformat(): n for n, t in enumerate(g.index)}
    c = g["c"].to_numpy()
    for r in rows:
        i = idx.get(r["time_et"])
        if i is None:
            continue
        d = 1 if r["direction"] == "bullish" else -1
        f = realtime.fail_threshold(r["kind"], d, g, i, prev, rt_signals.DEFAULT)
        if f is None:
            continue
        thr = f[0]; side = "below" if d > 0 else "above"
        base = {"time_et": r["time_et"], "kind": r["kind"], "direction": r["direction"],
                "side": side, "level": f"{thr:.2f}", "by": "close"}
        w.writerow({**base, "event": "set", "at_et": ""})
        for j in range(i + 1, len(g)):
            if (c[j] < thr) if d > 0 else (c[j] > thr):
                w.writerow({**base, "event": "failed", "at_et": (g.index[j] + dt.timedelta(minutes=1)).isoformat()})
                break
print("=====CSV=====")
print(out.getvalue(), end="")
print("=====END=====")

"""Read-only: replay today's IEX bars through rt_signals and show why each trigger did or did not fire."""
import datetime as dt, os, sys
sys.path.insert(0, os.getcwd())
import numpy as np, pandas as pd
import realtime, rt_signals
now = dt.datetime.now(dt.timezone.utc).astimezone(realtime.ET)
day = now.date()
g = realtime.fetch_today(day)
g = g[g.index + dt.timedelta(minutes=1) <= now]
prev = realtime.fetch_prev_day(day)
p = rt_signals.DEFAULT
o, h, l, c, v = (g[k].to_numpy() for k in "ohlcv")
print(f"bars {len(g)} up to {g.index[-1]:%H:%M} ET; open {o[0]:.2f}, high {h.max():.2f} at {g.index[h.argmax()]:%H:%M}, "
      f"low {l.min():.2f} at {g.index[l.argmin()]:%H:%M}, last {c[-1]:.2f}")
print(f"yesterday high {prev['h']:.2f} / low {prev['l']:.2f}")
print(f"opening range (first {p['or_min']} min): high {h[:p['or_min']].max():.2f}, low {l[:p['or_min']].min():.2f}")
r5 = pd.Series(c).pct_change(5) * 100
print(f"biggest 5-min moves: up {r5.max():.2f}% at {g.index[int(r5.idxmax())]:%H:%M}, down {r5.min():.2f}% at {g.index[int(r5.idxmin())]:%H:%M} (trigger needs 0.30%)")
tp = (h + l + c) / 3; vw = np.cumsum(tp * v) / np.maximum(np.cumsum(v), 1)
print("price vs VWAP by 5 min:", " ".join(f"{g.index[i]:%H:%M}{'+' if c[i] > vw[i] else '-'}" for i in range(0, len(g), 5)))
vr = [v[i] / max(v[i-20:i].mean(), 1) for i in range(20, len(g))]
if vr:
    k = int(np.argmax(vr)) + 20
    print(f"biggest volume ratio after 9:50: {max(vr):.1f}x at {g.index[k]:%H:%M}, bar move {(c[k]/o[k]-1)*100:+.2f}% (needs 3x and 0.08%)")
tr = rt_signals.triggers(g, prev, p)
print("raw triggers:", [(f"{g.index[i]:%H:%M}", d, k) for i, d, k in tr] or "none")
print("after limits:", [(f"{g.index[i]:%H:%M}", d, k) for i, d, k in rt_signals.combine(tr, p)] or "none")
# verify fixed realtime.py 15:19
# check 15:28
# check 15:41
# check new triggers 15:58

import datetime as dt, sys
sys.path.insert(0, ".")
import realtime, rt_signals
now = dt.datetime.now(dt.timezone.utc).astimezone(realtime.ET)
day = now.date()
g = realtime.fetch_today(day)
g = g[g.index + dt.timedelta(minutes=1) <= now]
prev = realtime.fetch_prev_day(day)
p = rt_signals.DEFAULT
print("prev", prev, "bars", len(g), "last", g.index[-1])
o = g["o"].iloc[0] if "o" in g else g.iloc[0, 0]
print("open", o)
def t(i): return (g.index[i].astimezone(dt.timezone(dt.timedelta(hours=2)))).strftime("%H:%M")
raw = rt_signals.triggers(g, prev, p)
print("RAW (Tallinn time):")
for i, d, k in raw: print(" ", t(i), "UP " if d > 0 else "DN ", k, round(float(g["c"].iloc[i]), 2))
print("SENT after cooldown/cap:")
for i, d, k in rt_signals.combine(raw, p): print(" ", t(i), "UP " if d > 0 else "DN ", k)
print(g.tail(3))

# test rule (not live): 0.4% bounce off the day's low after a 0.6% drop -> fade it (bearish);
# 0.4% pullback from the day's high after a 0.6% rise -> fade it (bullish)
import numpy as np
h, l, c = (g[k].to_numpy() for k in "hlc"); fl = fh = -1
print("FADE TEST RULE:")
for i in range(30, len(g)):
    il = int(np.argmin(l[:i + 1])); ih = int(np.argmax(h[:i + 1]))
    if il != fl and c[i] >= l[il] * 1.004 and h[:il + 1].max() >= l[il] * 1.006:
        print(" ", t(i), "DN  bounce may fade", round(c[i], 2), "score", rt_signals.resolve(g, i, -1, final=False)); fl = il
    if ih != fh and c[i] <= h[ih] * 0.996 and h[ih] >= l[:ih + 1].min() * 1.006:
        print(" ", t(i), "UP  pullback may fade", round(c[i], 2), "score", rt_signals.resolve(g, i, 1, final=False)); fh = ih
print("5-min moves of 0.25%+ since 18:00:")
for i in range(5, len(g)):
    r = c[i] / c[i-5] - 1
    if abs(r) >= 0.002 and g.index[i].hour * 60 + g.index[i].minute >= 11 * 60: print(" ", t(i), f"{r*100:+.2f}%", round(c[i], 2))

print("LAST 12 BARS (Tallinn):")
for i in range(len(g)-12, len(g)):
    print(" ", t(i), round(g["o"].iat[i],2), round(g["h"].iat[i],2), round(g["l"].iat[i],2), round(g["c"].iat[i],2), int(g["v"].iat[i]), "5m", f"{(g['c'].iat[i]/g['c'].iat[i-5]-1)*100:+.2f}%")
tp = (g["h"] + g["l"] + g["c"]) / 3
vw = (tp * g["v"]).cumsum() / g["v"].cumsum()
print("VWAP (IEX volume) last 12:")
for i in range(len(g)-12, len(g)): print(" ", t(i), round(vw.iat[i],2), "close", round(g["c"].iat[i],2))

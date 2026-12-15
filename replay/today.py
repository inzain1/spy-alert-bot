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

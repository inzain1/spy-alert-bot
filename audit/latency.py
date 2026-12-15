"""Read-only: how fresh are Alpaca's free IEX 1-minute bars right now? Never posts anywhere."""
import datetime as dt, os, time, requests
H = {"APCA-API-KEY-ID": os.environ["APCA_API_KEY_ID"], "APCA-API-SECRET-KEY": os.environ["APCA_API_SECRET_KEY"]}
start = dt.datetime.now(dt.timezone.utc).replace(hour=14, minute=30, second=0, microsecond=0).isoformat()
for k in range(6):
    time.sleep(60 - time.time() % 60 + 8)          # 8 s after the next minute closes, like the bot
    t = dt.datetime.now(dt.timezone.utc)
    r = requests.get("https://data.alpaca.markets/v2/stocks/SPY/bars", headers=H, timeout=20,
                     params={"timeframe": "1Min", "start": start, "feed": "iex", "limit": 10000})
    bars = r.json().get("bars") or []
    if not bars:
        print(f"check at {t:%H:%M:%S}Z: status {r.status_code}, no bars"); continue
    last = dt.datetime.fromisoformat(bars[-1]["t"].replace("Z", "+00:00"))
    lag = (t - (last + dt.timedelta(minutes=1))).total_seconds()
    print(f"check at {t:%H:%M:%S}Z: status {r.status_code}, {len(bars)} bars, newest bar {last:%H:%M}Z, "
          f"closed {lag:.0f} s before this check")

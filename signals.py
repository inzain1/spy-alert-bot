"""
Signal detection: turns indicators + zones into concrete, explainable
alerts. Three signal types, all directional (bullish/bearish):

  1. BOUNCE   -- price tests a support/resistance zone, rejects it, and
                 momentum + volume confirm the reaction.
  2. BREAKOUT -- price closes decisively through a well-tested zone with
                 above-average volume (continuation, not reaction).
  3. TREND    -- price is riding the fast EMA above/below the slow EMA and
                 VWAP, with RSI confirming -- a "the trend is your friend"
                 signal independent of any zone.

Every signal carries the exact numbers that triggered it so alerts are
auditable, not just "the bot says buy."
"""
from dataclasses import dataclass, field

import config
from indicators import Zone


@dataclass
class Signal:
    kind: str          # "bounce", "breakout", "trend"
    direction: str      # "bullish" or "bearish"
    price: float
    zone: Zone | None
    reasons: list[str] = field(default_factory=list)
    timestamp: object = None

    def dedup_key(self) -> str:
        zone_key = round(self.zone.level, 1) if self.zone else "none"
        return f"{self.kind}:{self.direction}:{zone_key}"


def detect_signals(df, zones: list[Zone]) -> list[Signal]:
    if len(df) < max(config.EMA_SLOW, config.RSI_LEN, config.ATR_LEN) + 2:
        return []

    last = df.iloc[-1]
    prev = df.iloc[-2]
    atr = last["ATR"]
    if not atr or atr != atr:  # NaN check
        return []

    signals: list[Signal] = []
    vol_ok = last["Volume"] >= config.VOLUME_CONFIRM_MULT * (last["VolAvg"] or 0)

    # --- Zone-based: bounce / breakout ------------------------------------
    touch_dist = atr * config.ZONE_TOUCH_ATR_MULT
    breakout_dist = atr * config.BREAKOUT_ATR_MULT

    for zone in zones:
        was_near = abs(prev["Close"] - zone.level) <= touch_dist or (
            prev["Low"] <= zone.level <= prev["High"]
        )
        dist_now = last["Close"] - zone.level

        # Bullish bounce: was near/at the zone, closed back above it,
        # RSI turning up, volume confirms.
        if was_near and dist_now > 0 and last["Close"] > last["Open"] and vol_ok and last["RSI"] > prev["RSI"]:
            signals.append(Signal(
                kind="bounce", direction="bullish", price=float(last["Close"]), zone=zone,
                reasons=[
                    f"Price tested {zone.label()} near {zone.level:.2f} and closed back above it",
                    f"RSI rising ({prev['RSI']:.0f} -> {last['RSI']:.0f})",
                    f"Volume {last['Volume']/last['VolAvg']:.1f}x recent average",
                ],
            ))

        # Bearish rejection at the zone (mirror case).
        if was_near and dist_now < 0 and last["Close"] < last["Open"] and vol_ok and last["RSI"] < prev["RSI"]:
            signals.append(Signal(
                kind="bounce", direction="bearish", price=float(last["Close"]), zone=zone,
                reasons=[
                    f"Price tested {zone.label()} near {zone.level:.2f} and was rejected",
                    f"RSI falling ({prev['RSI']:.0f} -> {last['RSI']:.0f})",
                    f"Volume {last['Volume']/last['VolAvg']:.1f}x recent average",
                ],
            ))

        # Bullish breakout: previously below/at the zone, now closes well
        # above it with volume.
        if prev["Close"] <= zone.level + touch_dist and dist_now > breakout_dist and vol_ok:
            signals.append(Signal(
                kind="breakout", direction="bullish", price=float(last["Close"]), zone=zone,
                reasons=[
                    f"Closed above {zone.label()} ({zone.level:.2f}) by more than {breakout_dist:.2f} (ATR-scaled)",
                    f"Volume {last['Volume']/last['VolAvg']:.1f}x recent average",
                ],
            ))

        # Bearish breakdown (mirror case).
        if prev["Close"] >= zone.level - touch_dist and dist_now < -breakout_dist and vol_ok:
            signals.append(Signal(
                kind="breakout", direction="bearish", price=float(last["Close"]), zone=zone,
                reasons=[
                    f"Closed below {zone.label()} ({zone.level:.2f}) by more than {breakout_dist:.2f} (ATR-scaled)",
                    f"Volume {last['Volume']/last['VolAvg']:.1f}x recent average",
                ],
            ))

    # --- Trend continuation (no zone required) -----------------------------
    ema_fast_col, ema_slow_col = f"EMA{config.EMA_FAST}", f"EMA{config.EMA_SLOW}"
    ema_fast, ema_slow, vwap = last[ema_fast_col], last[ema_slow_col], last["VWAP"]

    if last["Close"] > ema_fast > ema_slow > vwap and 50 < last["RSI"] < 75 and vol_ok:
        signals.append(Signal(
            kind="trend", direction="bullish", price=float(last["Close"]), zone=None,
            reasons=[
                f"Price above EMA{config.EMA_FAST} above EMA{config.EMA_SLOW} above VWAP (stacked uptrend)",
                f"RSI in bullish zone ({last['RSI']:.0f})",
                f"Volume {last['Volume']/last['VolAvg']:.1f}x recent average",
            ],
        ))

    if last["Close"] < ema_fast < ema_slow < vwap and 25 < last["RSI"] < 50 and vol_ok:
        signals.append(Signal(
            kind="trend", direction="bearish", price=float(last["Close"]), zone=None,
            reasons=[
                f"Price below EMA{config.EMA_FAST} below EMA{config.EMA_SLOW} below VWAP (stacked downtrend)",
                f"RSI in bearish zone ({last['RSI']:.0f})",
                f"Volume {last['Volume']/last['VolAvg']:.1f}x recent average",
            ],
        ))

    for s in signals:
        s.timestamp = last.name

    return _collapse_same_bar_duplicates(signals)


def _collapse_same_bar_duplicates(signals: list[Signal]) -> list[Signal]:
    """Multiple zones can get crossed at once -- most commonly at a gap
    open, where price leaps past several merged levels in a single bar --
    which would otherwise fire one near-identical signal per zone (seen in
    practice: 10+ near-simultaneous "breakout" alerts for what is really
    one gap event). Keep only the most representative signal per
    (kind, direction): the zone with the most confirming touches, tied
    broken by proximity to price. Trend signals have no zone and can't
    collide this way, so they pass through untouched."""
    best: dict[tuple[str, str], Signal] = {}
    for s in signals:
        key = (s.kind, s.direction)
        current = best.get(key)
        if current is None:
            best[key] = s
            continue
        cur_touches = current.zone.touches if current.zone else 0
        new_touches = s.zone.touches if s.zone else 0
        if new_touches > cur_touches:
            best[key] = s
        elif new_touches == cur_touches and s.zone and current.zone:
            if abs(s.zone.level - s.price) < abs(current.zone.level - current.price):
                best[key] = s
    return list(best.values())

"""
Signal detection: turns indicators + zones into concrete, explainable
alerts. Three signal types, all directional (bullish/bearish):

  1. BOUNCE   -- price tests a support/resistance zone, rejects it, and
                 momentum + volume confirm the reaction.
  2. BREAKOUT -- price closes decisively through a well-tested zone with
                 above-average volume (continuation, not reaction).
  3. TREND    -- price is on the right side of the fast EMA with RSI
                 agreeing -- a "the trend is your friend" signal
                 independent of any zone. This is a soft floor, not a
                 strict requirement: a full EMA-fast/EMA-slow/VWAP stack,
                 a stronger RSI push, and above-average volume all raise
                 the conviction score instead of gating the signal
                 outright, so a real-but-early lean still gets reported
                 (as a lower-conviction alert) rather than staying silent.

Every signal carries the exact numbers that triggered it so alerts are
auditable, not just "the bot says buy." Each signal also carries a 0-10
"conviction" score (see _score_conviction) -- a rough, purely technical
read of how strong the underlying move looks (volume, momentum, structure),
meant to help judge whether a given alert is worth acting on, not a
guarantee of anything.
"""
from dataclasses import dataclass, field

import config
from indicators import Zone, htf_trend


@dataclass
class Signal:
    kind: str          # "bounce", "breakout", "trend"
    direction: str      # "bullish" or "bearish"
    price: float
    zone: Zone | None
    reasons: list[str] = field(default_factory=list)
    timestamp: object = None
    conviction: int = 0                                    # 0-10, see _score_conviction
    conviction_reasons: list[str] = field(default_factory=list)

    def dedup_key(self) -> str:
        zone_key = round(self.zone.level, 1) if self.zone else "none"
        return f"{self.kind}:{self.direction}:{zone_key}"


def _clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


# Conviction banding, shared between alerts.py (display label, e.g. "High
# conviction") and backtest.py (segments win-rate stats per tier so
# filter_verdict() can judge an alert against its OWN tier's track record
# instead of one blanket number for the whole kind/direction). Defined once
# here so the two can never drift apart -- an alert that displays as "High
# conviction" is guaranteed to be graded against the "high" tier's stats.
CONVICTION_TIERS = ("low", "medium", "high")


def conviction_tier(score: int) -> str:
    """0-10 conviction score -> "low" / "medium" / "high" band."""
    if score >= 8:
        return "high"
    if score >= 5:
        return "medium"
    return "low"


def _score_conviction(
    direction: str,
    last,
    atr: float,
    zone: Zone | None,
    vol_ratio: float,
    ema_fast: float | None = None,
    ema_slow: float | None = None,
    vwap: float | None = None,
) -> tuple[int, list[str]]:
    """Rough 0-10 read of how technically strong this particular signal
    looks, from three equally-weighted sub-scores:

      - Volume: for zone-based signals (bounce/breakout), how far above
        the confirmation threshold volume actually ran (a bare-minimum
        squeak past VOLUME_CONFIRM_MULT scores low; a real volume spike
        scores high) -- those two kinds only ever reach this function
        after already clearing that gate (see detect_signals), so 0/10
        there means "barely squeaked past it," never "no volume." Trend
        signals are NOT volume-gated, so an ordinary, average-volume bar
        is the normal case for them, not a red flag -- scored instead
        against "average volume" as the midpoint: 0 at no volume, ~5 at
        the recent average, 10 at double the average or more. (Confirmed
        live: without this split, every trend alert's volume sub-score
        floored at 0-1/10 despite genuinely varied 0.5x-0.8x readings,
        because the gate-anchored scale doesn't apply to an ungated
        signal.)
      - Momentum: how far RSI has pushed past the neutral 50 line in the
        signal's direction.
      - Structure: for zone-based signals (bounce/breakout), how tested
        the zone is (touches) and how decisively price cleared it
        (ATR-scaled distance). For trend signals (no zone), how separated
        the fast EMA and VWAP are (a wider stack = a more established
        trend, not a fresh, wobbly one), halved unless the full
        EMA-fast/EMA-slow/VWAP stack is actually lined up in order --
        trend signals only need a soft directional lean to fire at all
        (see detect_signals), so this is what tells a fully-confirmed
        trend apart from a bare, early one.

    This is a heuristic, not a validated predictor -- treat it as a
    "does this look like a clean technical setup" gauge, not an edge
    computed from actual win-rate data. It has not itself been backtested
    (see backtest.py for the one thing on this project that has).
    """
    reasons: list[str] = []

    if zone is not None:
        vol_span = max(3.0 - config.VOLUME_CONFIRM_MULT, 0.01)
        vol_score = _clamp((vol_ratio - config.VOLUME_CONFIRM_MULT) / vol_span * 10, 0, 10)
    else:
        vol_score = _clamp(vol_ratio / 2.0 * 10, 0, 10)
    reasons.append(f"Volume {vol_score:.0f}/10 ({vol_ratio:.1f}x recent average)")

    rsi_edge = (last["RSI"] - 50) if direction == "bullish" else (50 - last["RSI"])
    momentum_score = _clamp(rsi_edge / 25 * 10, 0, 10)
    reasons.append(f"Momentum {momentum_score:.0f}/10 (RSI {last['RSI']:.0f})")

    if zone is not None:
        touches_score = _clamp(zone.touches / 5 * 10, 0, 10)
        clearance_atr = abs(last["Close"] - zone.level) / atr
        clearance_score = _clamp(clearance_atr / 1.5 * 10, 0, 10)
        structure_score = (touches_score + clearance_score) / 2
        reasons.append(
            f"Structure {structure_score:.0f}/10 ({zone.touches} touches on this zone, "
            f"{clearance_atr:.1f}x ATR clearance from it)"
        )
    else:
        if ema_fast is not None and vwap is not None and atr:
            spread_atr = abs(ema_fast - vwap) / atr
        else:
            spread_atr = 0.0
        spread_score = _clamp(spread_atr / 2.0 * 10, 0, 10)

        full_stack = False
        if ema_fast is not None and ema_slow is not None and vwap is not None:
            if direction == "bullish":
                full_stack = last["Close"] > ema_fast > ema_slow > vwap
            else:
                full_stack = last["Close"] < ema_fast < ema_slow < vwap

        # A signal that only clears the soft directional floor (see
        # detect_signals) but hasn't got the full EMA/VWAP stack lined up
        # yet is a real lean, just an early/unconfirmed one -- halve the
        # spread-based score rather than zeroing it out.
        structure_score = spread_score if full_stack else spread_score * 0.5
        reasons.append(
            f"Structure {structure_score:.0f}/10 (EMA{config.EMA_FAST}/VWAP spread {spread_atr:.1f}x ATR, "
            + ("full EMA/VWAP stack confirmed)" if full_stack else "partial stack only)")
        )

    overall = int(round(_clamp((vol_score + momentum_score + structure_score) / 3, 0, 10)))
    return overall, reasons


def detect_signals(df, zones: list[Zone]) -> list[Signal]:
    if len(df) < max(config.EMA_SLOW, config.RSI_LEN, config.ATR_LEN) + 2:
        return []

    last = df.iloc[-1]
    prev = df.iloc[-2]
    atr = last["ATR"]
    if not atr or atr != atr:  # NaN check
        return []

    signals: list[Signal] = []
    vol_ratio = last["Volume"] / (last["VolAvg"] or 1)
    vol_ok = vol_ratio >= config.VOLUME_CONFIRM_MULT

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
            conviction, conviction_reasons = _score_conviction("bullish", last, atr, zone, vol_ratio)
            signals.append(Signal(
                kind="bounce", direction="bullish", price=float(last["Close"]), zone=zone,
                reasons=[
                    f"Price tested {zone.label()} near {zone.level:.2f} and closed back above it",
                    f"RSI rising ({prev['RSI']:.0f} -> {last['RSI']:.0f})",
                    f"Volume {vol_ratio:.1f}x recent average",
                ],
                conviction=conviction, conviction_reasons=conviction_reasons,
            ))

        # Bearish rejection at the zone (mirror case).
        if was_near and dist_now < 0 and last["Close"] < last["Open"] and vol_ok and last["RSI"] < prev["RSI"]:
            conviction, conviction_reasons = _score_conviction("bearish", last, atr, zone, vol_ratio)
            signals.append(Signal(
                kind="bounce", direction="bearish", price=float(last["Close"]), zone=zone,
                reasons=[
                    f"Price tested {zone.label()} near {zone.level:.2f} and was rejected",
                    f"RSI falling ({prev['RSI']:.0f} -> {last['RSI']:.0f})",
                    f"Volume {vol_ratio:.1f}x recent average",
                ],
                conviction=conviction, conviction_reasons=conviction_reasons,
            ))

        # Bullish breakout: previously below/at the zone, now closes well
        # above it with volume.
        if prev["Close"] <= zone.level + touch_dist and dist_now > breakout_dist and vol_ok:
            conviction, conviction_reasons = _score_conviction("bullish", last, atr, zone, vol_ratio)
            signals.append(Signal(
                kind="breakout", direction="bullish", price=float(last["Close"]), zone=zone,
                reasons=[
                    f"Closed above {zone.label()} ({zone.level:.2f}) by more than {breakout_dist:.2f} (ATR-scaled)",
                    f"Volume {vol_ratio:.1f}x recent average",
                ],
                conviction=conviction, conviction_reasons=conviction_reasons,
            ))

        # Bearish breakdown (mirror case).
        if prev["Close"] >= zone.level - touch_dist and dist_now < -breakout_dist and vol_ok:
            conviction, conviction_reasons = _score_conviction("bearish", last, atr, zone, vol_ratio)
            signals.append(Signal(
                kind="breakout", direction="bearish", price=float(last["Close"]), zone=zone,
                reasons=[
                    f"Closed below {zone.label()} ({zone.level:.2f}) by more than {breakout_dist:.2f} (ATR-scaled)",
                    f"Volume {vol_ratio:.1f}x recent average",
                ],
                conviction=conviction, conviction_reasons=conviction_reasons,
            ))

    # --- Trend continuation (no zone required) -----------------------------
    # Only a soft directional floor is required for a trend signal to fire
    # at all: price on the right side of the fast EMA, RSI agreeing. This
    # used to also hard-require the full EMA-fast/EMA-slow/VWAP stack, a
    # tighter 50-75/25-50 RSI band, and above-average volume -- all real,
    # useful confirmations, but requiring every one of them simultaneously
    # meant a lot of genuine, tradeable directional drift (steady but
    # light-volume, or not yet fully stacked) produced silence instead of
    # a signal. Those checks now feed the conviction score instead (see
    # _score_conviction) -- a fresh/partial lean still gets reported, just
    # as a lower-conviction alert, while a fully-confirmed setup like the
    # old rule required still scores at the top of the range.
    ema_fast_col, ema_slow_col = f"EMA{config.EMA_FAST}", f"EMA{config.EMA_SLOW}"
    ema_fast, ema_slow, vwap = last[ema_fast_col], last[ema_slow_col], last["VWAP"]

    if last["Close"] > ema_fast and last["RSI"] > 50:
        conviction, conviction_reasons = _score_conviction(
            "bullish", last, atr, None, vol_ratio, ema_fast=ema_fast, ema_slow=ema_slow, vwap=vwap,
        )
        signals.append(Signal(
            kind="trend", direction="bullish", price=float(last["Close"]), zone=None,
            reasons=[
                f"Price above EMA{config.EMA_FAST} ({ema_fast:.2f})",
                f"RSI on the bullish side of 50 ({last['RSI']:.0f})",
                f"Volume {vol_ratio:.1f}x recent average",
            ],
            conviction=conviction, conviction_reasons=conviction_reasons,
        ))

    if last["Close"] < ema_fast and last["RSI"] < 50:
        conviction, conviction_reasons = _score_conviction(
            "bearish", last, atr, None, vol_ratio, ema_fast=ema_fast, ema_slow=ema_slow, vwap=vwap,
        )
        signals.append(Signal(
            kind="trend", direction="bearish", price=float(last["Close"]), zone=None,
            reasons=[
                f"Price below EMA{config.EMA_FAST} ({ema_fast:.2f})",
                f"RSI on the bearish side of 50 ({last['RSI']:.0f})",
                f"Volume {vol_ratio:.1f}x recent average",
            ],
            conviction=conviction, conviction_reasons=conviction_reasons,
        ))

    if config.HTF_FILTER_ENABLED and signals:
        signals = _apply_htf_filter(signals, htf_trend(df))

    for s in signals:
        s.timestamp = last.name

    return _collapse_same_bar_duplicates(signals)


def _apply_htf_filter(signals: list[Signal], htf: str) -> list[Signal]:
    """Drops signals whose direction disagrees with the higher-timeframe
    trend -- but only for the kinds listed in config.HTF_FILTER_KINDS
    (trend-following signals by default; see config.py for why bounce is
    deliberately excluded). Signals of other kinds pass through untouched.
    A "neutral" htf reading (no clean trend, or not enough higher-timeframe
    history yet) never filters anything -- there's nothing confident to
    disagree with."""
    if htf == "neutral":
        return signals
    survivors = []
    for s in signals:
        if s.kind not in config.HTF_FILTER_KINDS:
            survivors.append(s)
        elif s.direction == htf:
            s.reasons.append(f"{config.HTF_RESAMPLE_MINUTES}m trend agrees ({htf})")
            survivors.append(s)
    return survivors


def _collapse_same_bar_duplicates(signals: list[Signal]) -> list[Signal]:
    """Multiple zones can get crossed at once -- most commonly at a gap
    open, where price leaps past several merged levels in a single bar --
    which would otherwise fire one near-identical signal per zone (seen in
    practice: 10+ near-simultaneous "breakout" alerts for what is really
    one gap event). Keep only the most representative signal per
    (kind, direction): highest conviction first (it's the most informative
    single alert to send), tied broken by the zone with the most confirming
    touches, then by proximity to price. Trend signals have no zone and
    can't collide this way, so they pass through untouched."""
    best: dict[tuple[str, str], Signal] = {}
    for s in signals:
        key = (s.kind, s.direction)
        current = best.get(key)
        if current is None:
            best[key] = s
            continue
        if s.conviction != current.conviction:
            if s.conviction > current.conviction:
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

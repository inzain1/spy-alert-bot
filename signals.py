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
auditable, not just "the bot says buy." Each signal also carries a 0-10
"conviction" score (see _score_conviction) -- a rough, purely technical
read of how strong the underlying move looks (volume, momentum, structure),
meant to help judge whether a given alert is worth acting on, not a
guarantee of anything.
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
    conviction: int = 0                                    # 0-10, see _score_conviction
    conviction_reasons: list[str] = field(default_factory=list)

    def dedup_key(self) -> str:
        zone_key = round(self.zone.level, 1) if self.zone else "none"
        return f"{self.kind}:{self.direction}:{zone_key}"


def _clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


def _score_conviction(
    direction: str,
    last,
    atr: float,
    zone: Zone | None,
    vol_ratio: float,
    ema_fast: float | None = None,
    vwap: float | None = None,
) -> tuple[int, list[str]]:
    """Rough 0-10 read of how technically strong this particular signal
    looks, from three equally-weighted sub-scores:

      - Volume: how far above the confirmation threshold volume actually
        ran (a bare-minimum squeak past VOLUME_CONFIRM_MULT scores low; a
        real volume spike scores high).
      - Momentum: how far RSI has pushed past the neutral 50 line in the
        signal's direction.
      - Structure: for zone-based signals (bounce/breakout), how tested
        the zone is (touches) and how decisively price cleared it
        (ATR-scaled distance). For trend signals (no zone), how separated
        the fast EMA and VWAP are (a wider stack = a more established
        trend, not a fresh, wobbly one).

    This is a heuristic, not a validated predictor -- treat it as a
    "does this look like a clean technical setup" gauge, not an edge
    computed from actual win-rate data. It has not itself been backtested
    (see backtest.py for the one thing on this project that has).
    """
    reasons: list[str] = []

    vol_span = max(3.0 - config.VOLUME_CONFIRM_MULT, 0.01)
    vol_score = _clamp((vol_ratio - config.VOLUME_CONFIRM_MULT) / vol_span * 10, 0, 10)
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
        spread_atr = abs(ema_fast -

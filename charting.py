"""Create and open trade, day, and scalp-chart visualizations using Matplotlib and Tkinter."""

from __future__ import annotations

import math
import numpy as np
import pandas as pd
import tkinter as tk
from tkinter import ttk, messagebox

from matplotlib.figure import Figure
from matplotlib.artist import Artist
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg, NavigationToolbar2Tk
from matplotlib.patches import Rectangle, Patch, ConnectionPatch
from matplotlib.ticker import FuncFormatter, Locator, MaxNLocator
from matplotlib.transforms import blended_transform_factory

import config
from config import PRE_ENTRY_MINUTES, POST_EXIT_BARS, FIGSIZE, FIG_DPI

RSI_PERIOD = 14
MA_LONG_PERIOD = 80
BOLLINGER_PERIOD = 20
BOLLINGER_STD_DEV = 2


def _price_fmt(root: str, value: float) -> str:
    if pd.isna(value):
        return "—"
    if root == "WIN":
        return f"{value:,.0f}"
    return f"{value:,.1f}"


def _ts_ms(dt) -> str:
    dt = pd.Timestamp(dt)
    return f"{dt:%H:%M:%S}.{dt.microsecond // 1000:03d}"


def _find_bar_pos(day: pd.DataFrame, dt: pd.Timestamp) -> int:
    minute = pd.Timestamp(dt).floor("min")
    exact = np.flatnonzero(day["DateTime"].values == np.datetime64(minute))
    if len(exact):
        return int(exact[0])
    delta = (day["DateTime"] - minute).abs()
    return int(delta.argmin())


def _fractional_x(window: pd.DataFrame, dt: pd.Timestamp) -> float:
    minute = pd.Timestamp(dt).floor("min")
    matches = np.flatnonzero(window["DateTime"].values == np.datetime64(minute))
    if len(matches):
        seconds = (pd.Timestamp(dt) - minute).total_seconds()
        return float(matches[0]) + min(max(seconds / 60.0, 0.0), 0.98)
    delta = (window["DateTime"] - minute).abs()
    return float(delta.argmin())


def _rsi(series: pd.Series, period: int = RSI_PERIOD) -> pd.Series:
    delta = series.diff()
    up = delta.clip(lower=0)
    down = -delta.clip(upper=0)
    avg_up = up.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    avg_down = down.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    rs = avg_up / avg_down.replace(0, np.nan)
    rsi = 100 - (100 / (1 + rs))
    return rsi.bfill()


def _reference_bar_seconds() -> int:
    interval = config.TRADE_REFERENCE_BAR_SEC
    if type(interval) is not int or interval not in (1, 15, 60):
        raise ValueError("TRADE_REFERENCE_BAR_SEC must be 1, 15, or 60.")
    return interval


def _reference_bars(bars: pd.DataFrame, interval_sec: int) -> pd.DataFrame:
    """Aggregate one-second bars into completed, session-aligned reference bars."""
    data = bars[["DateTime", "High", "Low", "Close", "Ticks"]].copy()
    data["DateTime"] = pd.to_datetime(data["DateTime"])
    data["SessionDate"] = data["DateTime"].dt.normalize()
    data["PeriodEnd"] = data["DateTime"].dt.floor(f"{interval_sec}s") + pd.Timedelta(seconds=interval_sec)
    observed = data.loc[data["Ticks"].gt(0)].groupby(
        ["SessionDate", "PeriodEnd"], sort=True
    ).agg(High=("High", "max"), Low=("Low", "min"), Close=("Close", "last"))

    completed = []
    for session_date, session in data.groupby("SessionDate", sort=True):
        first = session["DateTime"].iloc[0]
        last = session["DateTime"].iloc[-1]
        first_end = first.ceil(f"{interval_sec}s") + pd.Timedelta(seconds=interval_sec)
        last_end = last.floor(f"{interval_sec}s") + pd.Timedelta(seconds=interval_sec)
        if first_end > last_end:
            continue
        ends = pd.date_range(first_end, last_end, freq=f"{interval_sec}s")
        try:
            reference = observed.xs(session_date, level="SessionDate").reindex(ends)
        except KeyError:
            reference = pd.DataFrame(index=ends, columns=["High", "Low", "Close"], dtype=float)
        reference["Close"] = reference["Close"].ffill()
        reference["High"] = reference["High"].fillna(reference["Close"])
        reference["Low"] = reference["Low"].fillna(reference["Close"])
        reference["SessionDate"] = session_date
        reference.index.name = "DateTime"
        completed.append(reference.reset_index())
    if not completed:
        return pd.DataFrame(columns=["DateTime", "High", "Low", "Close", "SessionDate"])
    return pd.concat(completed, ignore_index=True)


def _add_bollinger_bands(bars: pd.DataFrame) -> pd.DataFrame:
    if "Ticks" not in bars:
        middle = bars["Close"].rolling(BOLLINGER_PERIOD, min_periods=BOLLINGER_PERIOD).mean()
        deviation = bars["Close"].rolling(
            BOLLINGER_PERIOD, min_periods=BOLLINGER_PERIOD
        ).std(ddof=0)
        bars["BBUpper"] = middle + BOLLINGER_STD_DEV * deviation
        bars["BBLower"] = middle - BOLLINGER_STD_DEV * deviation
        return bars

    interval = _reference_bar_seconds()
    reference = _reference_bars(bars, interval)
    middle = reference.groupby("SessionDate", sort=False)["Close"].transform(
        lambda close: close.rolling(BOLLINGER_PERIOD, min_periods=BOLLINGER_PERIOD).mean()
    )
    deviation = reference.groupby("SessionDate", sort=False)["Close"].transform(
        lambda close: close.rolling(BOLLINGER_PERIOD, min_periods=BOLLINGER_PERIOD).std(ddof=0)
    )
    reference["BBUpper"] = middle + BOLLINGER_STD_DEV * deviation
    reference["BBLower"] = middle - BOLLINGER_STD_DEV * deviation
    reference["BBIntervalSec"] = interval
    bands = pd.merge_asof(
        bars[["DateTime"]].assign(SessionDate=pd.to_datetime(bars["DateTime"]).dt.normalize())
        .sort_values("DateTime"),
        reference[["DateTime", "SessionDate", "BBUpper", "BBLower", "BBIntervalSec"]]
        .sort_values("DateTime"),
        on="DateTime", by="SessionDate", direction="backward",
    )
    bars["BBUpper"] = bands["BBUpper"].to_numpy()
    bars["BBLower"] = bands["BBLower"].to_numpy()
    bars["BBIntervalSec"] = interval
    return bars


def _plot_bollinger_bands(ax, x, bars: pd.DataFrame) -> None:
    upper = bars["BBUpper"].to_numpy()
    lower = bars["BBLower"].to_numpy()
    valid = np.isfinite(upper) & np.isfinite(lower)
    ax.fill_between(x, lower, upper, where=valid, color="#8b5cf6", alpha=0.10,
                    interpolate=False, zorder=1)
    interval = bars["BBIntervalSec"].iloc[0] if "BBIntervalSec" in bars else None
    period = (f"{BOLLINGER_PERIOD} x {interval}s" if interval is not None
              else str(BOLLINGER_PERIOD))
    upper_line, = ax.plot(
        x, upper, color="#7c3aed", linewidth=0.9, linestyle="--",
        label=f"Bollinger Bands ({period}, {BOLLINGER_STD_DEV} SD)", zorder=2,
        drawstyle="steps-post" if interval is not None else "default",
    )
    ax.plot(x, lower, color="#7c3aed", linewidth=0.9, linestyle="--",
            label="_nolegend_", zorder=2)
    return upper_line


def _add_solange_bands(df: pd.DataFrame, period: int = 200, mult_int: float = 14.0, mult_ext: float = 19.0) -> pd.DataFrame:
    close = df["Close"].astype(float)
    high = df["High"].astype(float)
    low = df["Low"].astype(float)
    prev_close = close.shift(1).fillna(close.iloc[0]) if len(df) else close
    tr = pd.concat([high - low, (high - prev_close).abs(), (low - prev_close).abs()], axis=1).max(axis=1)
    base = close.rolling(period, min_periods=1).mean()
    atr = tr.rolling(period, min_periods=1).mean()
    return df.assign(
        SolUpperInt=base + mult_int * atr,
        SolUpperExt=base + mult_ext * atr,
        SolLowerInt=base - mult_int * atr,
        SolLowerExt=base - mult_ext * atr,
    )


def _plot_solange_bands(ax, x, bars: pd.DataFrame) -> None:
    if "SolUpperExt" not in bars:
        bars = _add_solange_bands(bars)
    u_int = bars["SolUpperInt"].to_numpy()
    u_ext = bars["SolUpperExt"].to_numpy()
    l_int = bars["SolLowerInt"].to_numpy()
    l_ext = bars["SolLowerExt"].to_numpy()
    u_valid = np.isfinite(u_int) & np.isfinite(u_ext)
    l_valid = np.isfinite(l_int) & np.isfinite(l_ext)
    ax.fill_between(x, u_int, u_ext, where=u_valid, color="#ffb09c", alpha=0.22, zorder=1)
    ax.plot(x, u_ext, color="#ffb09c", linewidth=0.8, label="Upper Solange (14/19)", zorder=2)
    ax.plot(x, u_int, color="#ffb09c", linewidth=0.8, label="_nolegend_", zorder=2)
    ax.fill_between(x, l_ext, l_int, where=l_valid, color="#008080", alpha=0.20, zorder=1)
    ax.plot(x, l_int, color="#008080", linewidth=0.8, label="Lower Solange (14/19)", zorder=2)
    ax.plot(x, l_ext, color="#008080", linewidth=0.8, label="_nolegend_", zorder=2)


def _place_day_trade_labels(ax, items, n_bars: int):
    """Place day-overview trade labels using collision-aware vertical/horizontal staggering."""
    if not items:
        return
    rows_y = [0.70, 0.755, 0.81, 0.865, 0.92]
    fontsize = 6.8 if len(items) > 20 else 7.5
    char_w = max(n_bars, 1) * (0.0085 if fontsize < 7.0 else 0.0095)
    min_x = 0.0
    max_x = float(max(n_bars - 1, 1))
    row_spans: list[list[tuple[float, float]]] = [[] for _ in rows_y]

    def _fits(row_idx: int, cx: float, half_w: float) -> bool:
        lo, hi = cx - half_w, cx + half_w
        return all(hi <= s or lo >= e for s, e in row_spans[row_idx])

    for number, pl, entry_x, entry_price, color in items:
        text = f"#{number}  {pl:+.0f}"
        half_w = max(len(text) * char_w * 0.52, max(n_bars, 1) * 0.028)
        lo_bound = min(min_x + half_w, max_x)
        hi_bound = max(max_x - half_w, lo_bound)
        base_x = min(max(entry_x, lo_bound), hi_bound)
        preferred = (number - 1) % len(rows_y)
        row_order = [preferred] + [r for r in range(len(rows_y)) if r != preferred]

        chosen_x, chosen_r = None, None
        step = max(half_w * 0.35, 0.5)
        max_steps = int(max(n_bars, 10) / step) + 2
        for k in range(max_steps):
            offsets = [0.0] if k == 0 else [k * step, -k * step]
            for dx in offsets:
                cx = base_x + dx
                if cx < lo_bound or cx > hi_bound:
                    continue
                for r in row_order:
                    if _fits(r, cx, half_w):
                        chosen_x, chosen_r = cx, r
                        break
                if chosen_x is not None:
                    break
            if chosen_x is not None:
                break

        if chosen_x is None:
            chosen_x, chosen_r = base_x, preferred

        row_spans[chosen_r].append((chosen_x - half_w, chosen_x + half_w))
        ax.annotate(
            text, xy=(entry_x, entry_price),
            xytext=(chosen_x, rows_y[chosen_r]),
            textcoords=blended_transform_factory(ax.transData, ax.transAxes),
            ha="center", va="bottom", fontsize=fontsize, color=color, fontweight="bold",
            bbox=dict(boxstyle="round,pad=0.12", fc="white", ec=color, alpha=0.95),
            arrowprops=dict(arrowstyle="-", lw=0.6, color=color),
            zorder=7,
        )


def get_trade_window(market: pd.DataFrame, trade: pd.Series):
    session_date = trade["EntryDT"].date()
    day = market[market["SessionDate"] == session_date].copy().reset_index(drop=True)
    if day.empty:
        raise ValueError(f"No {trade['Root']} 1-minute data found for {session_date:%d/%m/%Y}.")

    if "RSI14" not in day.columns:
        day["RSI14"] = _rsi(day["Close"], RSI_PERIOD)

    day["MA80"] = day["Close"].rolling(MA_LONG_PERIOD, min_periods=1).mean()

    typical_price = (day["High"] + day["Low"] + day["Close"]) / 3.0
    vwap_weight = day["Quantity"].fillna(0).clip(lower=0)
    cumulative_weight = vwap_weight.cumsum()
    cumulative_pv = (typical_price * vwap_weight).cumsum()
    day["VWAP"] = cumulative_pv.div(cumulative_weight.replace(0, np.nan)).ffill()
    _add_bollinger_bands(day)

    entry_pos = _find_bar_pos(day, trade["EntryDT"])
    exit_pos = _find_bar_pos(day, trade["ExitDT"])
    start_time = trade["EntryDT"] - pd.Timedelta(minutes=PRE_ENTRY_MINUTES)
    candidate = np.flatnonzero(day["DateTime"].values >= np.datetime64(start_time.floor("min")))
    start_pos = int(candidate[0]) if len(candidate) else 0
    start_pos = min(start_pos, entry_pos)
    end_pos = min(len(day) - 1, exit_pos + POST_EXIT_BARS)

    window = day.iloc[start_pos:end_pos + 1].copy().reset_index(drop=True)
    return day, window, entry_pos, exit_pos


def trade_metrics(day: pd.DataFrame, trade: pd.Series):
    entry_pos = _find_bar_pos(day, trade["EntryDT"])
    exit_pos = _find_bar_pos(day, trade["ExitDT"])
    lo, hi = sorted((entry_pos, exit_pos))
    held = day.iloc[lo:hi + 1]
    entry = float(trade["EntryPrice"])
    exitp = float(trade["ExitPrice"])
    long_trade = trade["Side"] == "LONG"

    if long_trade:
        mfe = held["High"].max() - entry
        mae = entry - held["Low"].min()
        realized = exitp - entry
    else:
        mfe = entry - held["Low"].min()
        mae = held["High"].max() - entry
        realized = entry - exitp

    mfe = max(float(mfe), 0.0)
    mae = max(float(mae), 0.0)
    capture = (realized / mfe * 100.0) if mfe > 0 else np.nan

    row = day.iloc[entry_pos]
    aligned = (row["MA9"] >= row["MA20"]) if long_trade else (row["MA9"] <= row["MA20"])

    return {
        "mfe": mfe,
        "mae": mae,
        "realized": realized,
        "capture": capture,
        "ma9": row["MA9"],
        "ma20": row["MA20"],
        "ma80": row["MA80"],
        "vwap": row["VWAP"],
        "aligned": bool(aligned),
        "day_high": row["DayHighKnown"],
        "day_low": row["DayLowKnown"],
        "prev_high": row["PrevHigh"],
        "prev_low": row["PrevLow"],
    }


def _annotate_trade_points(ax, trade: pd.Series, entry_x: float, exit_x: float, entry_y: float, exit_y: float,
                           n_bars: int):
    root = trade["Root"]
    entry_text = f"ENTRY  {_ts_ms(trade['EntryDT'])}   {_price_fmt(root, trade['EntryPrice'])}"
    exit_text = f"EXIT  {_ts_ms(trade['ExitDT'])}   {_price_fmt(root, trade['ExitPrice'])}"

    trans = blended_transform_factory(ax.transData, ax.transAxes)

    def _ha(x):
        if x <= n_bars * 0.18:
            return "left"
        if x >= n_bars * 0.82:
            return "right"
        return "center"

    is_long = trade["Side"] == "LONG"
    entry_color = "#15803d" if is_long else "#b91c1c"
    exit_color = "#b91c1c" if is_long else "#15803d"

    ax.annotate(
        entry_text,
        xy=(entry_x, entry_y), xycoords="data",
        xytext=(entry_x, 0.82), textcoords=trans,
        ha=_ha(entry_x), va="top", fontsize=8.5, fontweight="bold",
        bbox=dict(boxstyle="round,pad=0.25", fc="white", ec=entry_color, lw=1.2, alpha=0.95),
        arrowprops=dict(arrowstyle="->", lw=1.0, color=entry_color),
        zorder=8,
    )

    ax.annotate(
        exit_text,
        xy=(exit_x, exit_y), xycoords="data",
        xytext=(exit_x, 0.08), textcoords=trans,
        ha=_ha(exit_x), va="bottom", fontsize=8.5, fontweight="bold",
        bbox=dict(boxstyle="round,pad=0.25", fc="white", ec=exit_color, lw=1.2, alpha=0.95),
        arrowprops=dict(arrowstyle="->", lw=1.0, color=exit_color),
        zorder=8,
    )


def _create_group_trade_figure(market: pd.DataFrame, selected_trade: pd.Series, group_df: pd.DataFrame):
    """
    One ENTRY + ALL exits on same chart.
    """
    group_df = group_df.sort_values("ExitDT").reset_index(drop=True)
    root = selected_trade["Root"]
    side = selected_trade["Side"]

    entry_dt = pd.to_datetime(group_df["EntryDT"].min())
    entry_price = float(group_df["EntryPrice"].iloc[0])
    session_date = entry_dt.date()

    day = market[market["SessionDate"] == session_date].copy().reset_index(drop=True)
    if day.empty:
        raise ValueError(f"No {root} 1-minute data found for {session_date:%d/%m/%Y}.")

    if "RSI14" not in day.columns:
        day["RSI14"] = _rsi(day["Close"], RSI_PERIOD)
    day["MA80"] = day["Close"].rolling(MA_LONG_PERIOD, min_periods=1).mean()

    typical_price = (day["High"] + day["Low"] + day["Close"]) / 3.0
    w = day["Quantity"].fillna(0).clip(lower=0)
    day["VWAP"] = (typical_price * w).cumsum().div(w.cumsum().replace(0, np.nan)).ffill()
    _add_bollinger_bands(day)

    last_exit_dt = pd.to_datetime(group_df["ExitDT"].max())
    entry_pos = _find_bar_pos(day, entry_dt)
    last_exit_pos = _find_bar_pos(day, last_exit_dt)

    start_time = entry_dt - pd.Timedelta(minutes=PRE_ENTRY_MINUTES)
    candidate = np.flatnonzero(day["DateTime"].values >= np.datetime64(start_time.floor("min")))
    start_pos = int(candidate[0]) if len(candidate) else 0
    start_pos = min(start_pos, entry_pos)
    end_pos = min(len(day) - 1, last_exit_pos + POST_EXIT_BARS)

    window = day.iloc[start_pos:end_pos + 1].copy().reset_index(drop=True)

    fig = Figure(figsize=FIGSIZE, dpi=FIG_DPI)
    gs = fig.add_gridspec(4, 1, height_ratios=[0.8, 6.3, 1.3, 0.75], hspace=0.03)
    axr = fig.add_subplot(gs[0])
    ax = fig.add_subplot(gs[1], sharex=axr)
    axv = fig.add_subplot(gs[2], sharex=axr)
    axi = fig.add_subplot(gs[3])
    axi.axis("off")

    x = np.arange(len(window))
    candle_width = 0.66

    axr.plot(x, window["RSI14"], linewidth=1.0, color="#7c3aed")
    axr.axhline(70, color="#b91c1c", linewidth=0.8, linestyle="--")
    axr.axhline(30, color="#15803d", linewidth=0.8, linestyle="--")
    axr.set_ylim(0, 100)
    axr.set_ylabel("RSI", fontsize=8)
    axr.tick_params(axis="y", labelsize=8)

    price_span = max(window["High"].max() - window["Low"].min(), 1.0)
    min_body = price_span * 0.00035
    for i, row in window.iterrows():
        o, h, l, c = row["Open"], row["High"], row["Low"], row["Close"]
        ax.vlines(i, l, h, color="black", linewidth=0.8, zorder=2)
        lower = min(o, c)
        height = max(abs(c - o), min_body)
        face = "white" if c >= o else "black"
        ax.add_patch(Rectangle((i - candle_width / 2, lower), candle_width, height,
                               facecolor=face, edgecolor="black", linewidth=0.8, zorder=3))

    _plot_bollinger_bands(ax, x, window)
    _plot_solange_bands(ax, x, window)
    ax.plot(x, window["MA9"], linewidth=1.3, label="MA 9", color="#d97706")
    ax.plot(x, window["MA20"], linewidth=1.3, label="MA 20", color="#2563eb")
    ax.plot(x, window["MA80"], linewidth=1.25, label="MA 80", color="#111827")
    ax.plot(x, window["VWAP"], linewidth=2, label="Daily VWAP", color="yellow")
    ax.plot(x, window["DayHighKnown"], linewidth=1.0, label="Day high", color="#15803d")
    ax.plot(x, window["DayLowKnown"], linewidth=1.0, label="Day low", color="#991b1b")

    prev_high = window["PrevHigh"].dropna()
    prev_low = window["PrevLow"].dropna()
    if not prev_high.empty:
        ax.axhline(prev_high.iloc[0], linestyle="--", linewidth=1.0, color="#7e22ce", label="Prev session H/L")
    if not prev_low.empty:
        ax.axhline(prev_low.iloc[0], linestyle="--", linewidth=1.0, color="#7e22ce")

    entry_x = _fractional_x(window, entry_dt)
    candle_entry_p = entry_price  # real entry price

    is_long = side == "LONG"
    entry_color = "#15803d" if is_long else "#b91c1c"

    leg_pls = []
    for idx, leg in group_df.iterrows():
        exit_dt = pd.to_datetime(leg["ExitDT"])
        exit_px = float(leg["ExitPrice"])
        exit_x = _fractional_x(window, exit_dt)
        candle_exit_p = exit_px  # real exit price

        box_x = entry_x
        box_w = max(exit_x - entry_x, 0.22)
        box_y = min(candle_entry_p, candle_exit_p)
        box_h = max(abs(candle_exit_p - candle_entry_p), price_span * 0.006)

        pl = float(leg["PL"])
        leg_pls.append(pl)
        color = "#15803d" if pl > 0 else "#b91c1c" if pl < 0 else "#6b7280"

        ax.add_patch(Rectangle(
            (box_x, box_y), box_w, box_h,
            facecolor=color, alpha=0.18,
            edgecolor=color, linestyle="--", linewidth=1.2, zorder=4
        ))

        ax.plot([entry_x, exit_x], [candle_entry_p, candle_exit_p], color=color, linewidth=1.8, zorder=5)
        ax.scatter([exit_x], [candle_exit_p], s=55, marker="X", color="#111827",
                   edgecolor="white", linewidth=0.5, zorder=6)
        ax.annotate(
            f"E{idx + 1} {_ts_ms(exit_dt)}  {_price_fmt(root, exit_px)}  ({pl:+.2f})",
            xy=(exit_x, candle_exit_p),
            xytext=(6, 10 if pl >= 0 else -14),
            textcoords="offset points",
            fontsize=7.5,
            ha="left",
            va="bottom" if pl >= 0 else "top",
            bbox=dict(boxstyle="round,pad=0.15", fc="white", ec=color, alpha=0.9),
            arrowprops=dict(arrowstyle="-", lw=0.7, color=color),
            zorder=8
        )

    ax.scatter([entry_x], [candle_entry_p], s=90, marker="^" if is_long else "v",
               color=entry_color, edgecolor="black", linewidth=0.6, zorder=7)
    ax.annotate(
        f"ENTRY {_ts_ms(entry_dt)}  {_price_fmt(root, entry_price)}",
        xy=(entry_x, candle_entry_p),
        xytext=(-8, 26 if is_long else -26),
        textcoords="offset points",
        fontsize=8.5,
        ha="right",
        va="bottom" if is_long else "top",
        bbox=dict(boxstyle="round,pad=0.2", fc="white", ec=entry_color, alpha=0.95),
        arrowprops=dict(arrowstyle="->", lw=0.9, color=entry_color),
        zorder=9
    )

    visible_low = min(float(window["Low"].min()), entry_price, float(group_df["ExitPrice"].min()))
    visible_high = max(float(window["High"].max()), entry_price, float(group_df["ExitPrice"].max()))
    visible_span = max(visible_high - visible_low, 1.0)
    ax.set_ylim(visible_low - visible_span * 0.05, visible_high + visible_span * 0.16)
    ax.set_ylabel("Price")
    ax.legend(loc="upper right", fontsize=8, ncol=4, framealpha=0.9)

    volumes = window["Quantity"].fillna(0)
    axv.bar(x, volumes, width=0.66, color="#6b7280", align="center")
    axv.set_ylabel("Qty")

    step = max(1, math.ceil(len(window) / 12))
    ticks = list(range(0, len(window), step))
    if len(window) - 1 not in ticks:
        ticks.append(len(window) - 1)
    labels = [window.iloc[i]["DateTime"].strftime("%H:%M") for i in ticks]
    axv.set_xticks(ticks)
    axv.set_xticklabels(labels, fontsize=8)
    axr.set_xticks(ticks)
    ax.tick_params(labelbottom=False)
    axr.tick_params(labelbottom=False)

    for axis in (axr, ax, axv):
        axis.set_axisbelow(True)
        axis.grid(True, axis="y", alpha=0.18)
        axis.grid(True, axis="x", alpha=0.11)
        axis.margins(x=0.01)

    total_pl = float(np.nansum(leg_pls))
    qty_group = len(group_df)
    wins = int((group_df["PL"] > 0).sum())
    losses = int((group_df["PL"] < 0).sum())

    result_word = "WIN" if total_pl > 0 else "LOSS" if total_pl < 0 else "FLAT"
    fig.suptitle(
        f"{selected_trade['Ativo']}  {entry_dt:%d/%m/%Y}   {side}   "
        f"Qty group {qty_group}   Group P/L R$ {total_pl:.2f} ({result_word})   "
        f"Entry {_ts_ms(entry_dt)}  Last exit {_ts_ms(last_exit_dt)}",
        x=0.07, ha="left", fontsize=12, fontweight="bold", y=0.985
    )

    info_line = (
        f"Position legs: {qty_group}     Wins: {wins}     Losses: {losses}     "
        f"Best leg: R$ {group_df['PL'].max():.2f}     Worst leg: R$ {group_df['PL'].min():.2f}"
    )
    axi.text(0.01, 0.5, info_line, va="center", ha="left", fontsize=9.2, transform=axi.transAxes)

    fig.subplots_adjust(left=0.07, right=0.985, top=0.955, bottom=0.055, hspace=0.10)
    return fig


def create_trade_figure(market: pd.DataFrame, trade: pd.Series):
    day, window, _, _ = get_trade_window(market, trade)
    metrics = trade_metrics(day, trade)
    root = trade["Root"]

    fig = Figure(figsize=FIGSIZE, dpi=FIG_DPI)
    gs = fig.add_gridspec(4, 1, height_ratios=[0.8, 6.3, 1.3, 0.55], hspace=0.03)
    axr = fig.add_subplot(gs[0])
    ax = fig.add_subplot(gs[1], sharex=axr)
    axv = fig.add_subplot(gs[2], sharex=axr)
    axi = fig.add_subplot(gs[3])
    axi.axis("off")

    x = np.arange(len(window))
    candle_width = 0.66

    axr.plot(x, window["RSI14"], linewidth=1.0, color="#7c3aed")
    axr.axhline(70, color="#b91c1c", linewidth=0.8, linestyle="--")
    axr.axhline(30, color="#15803d", linewidth=0.8, linestyle="--")
    axr.set_ylim(0, 100)
    axr.set_ylabel("RSI", fontsize=8)
    axr.tick_params(axis="y", labelsize=8)

    price_span = max(window["High"].max() - window["Low"].min(), 1.0)
    min_body = price_span * 0.00035
    for i, row in window.iterrows():
        o, h, l, c = row["Open"], row["High"], row["Low"], row["Close"]
        ax.vlines(i, l, h, color="black", linewidth=0.8, zorder=2)
        lower = min(o, c)
        height = max(abs(c - o), min_body)
        face = "white" if c >= o else "black"
        ax.add_patch(Rectangle((i - candle_width / 2, lower), candle_width, height,
                               facecolor=face, edgecolor="black", linewidth=0.8, zorder=3))

    _plot_bollinger_bands(ax, x, window)
    _plot_solange_bands(ax, x, window)
    ax.plot(x, window["MA9"], linewidth=1.3, label="MA 9", color="#d97706")
    ax.plot(x, window["MA20"], linewidth=1.3, label="MA 20", color="#2563eb")
    ax.plot(x, window["MA80"], linewidth=1.25, label="MA 80", color="#111827")
    ax.plot(x, window["VWAP"], linewidth=2, label="Daily VWAP", color="yellow")
    ax.plot(x, window["DayHighKnown"], linewidth=1.0, label="Day high", color="#15803d")
    ax.plot(x, window["DayLowKnown"], linewidth=1.0, label="Day low", color="#991b1b")

    prev_high = window["PrevHigh"].dropna()
    prev_low = window["PrevLow"].dropna()
    if not prev_high.empty:
        ax.axhline(prev_high.iloc[0], linestyle="--", linewidth=1.0, color="#7e22ce", label="Prev session H/L")
    if not prev_low.empty:
        ax.axhline(prev_low.iloc[0], linestyle="--", linewidth=1.0, color="#7e22ce")

    entry_x = _fractional_x(window, trade["EntryDT"])
    exit_x = _fractional_x(window, trade["ExitDT"])

    candle_entry_p = float(trade["EntryPrice"])
    candle_exit_p = float(trade["ExitPrice"])

    box_x = entry_x
    box_w = max(exit_x - entry_x, 0.25)
    box_y = min(candle_entry_p, candle_exit_p)
    box_h = max(abs(candle_exit_p - candle_entry_p), price_span * 0.008)

    box_color = "#15803d" if trade["PL"] >= 0 else "#b91c1c"

    trade_box = Rectangle(
        (box_x, box_y), box_w, box_h,
        facecolor=box_color, alpha=0.30,
        edgecolor=box_color, linestyle="--", linewidth=1.8,
        zorder=5, label="Trade Box"
    )
    ax.add_patch(trade_box)

    _annotate_trade_points(ax, trade, entry_x, exit_x, candle_entry_p, candle_exit_p, len(window))

    visible_low = min(float(window["Low"].min()), candle_entry_p, candle_exit_p)
    visible_high = max(float(window["High"].max()), candle_entry_p, candle_exit_p)
    visible_span = max(visible_high - visible_low, 1.0)
    ax.set_ylim(visible_low - visible_span * 0.30, visible_high + visible_span * 0.15)

    result_word = "WIN" if trade["PL"] > 0 else "LOSS" if trade["PL"] < 0 else "FLAT"
    fig.suptitle(
        f"{trade['Ativo']}  {trade['EntryDT']:%d/%m/%Y}   {trade['Side']}   "
        f"Qty {trade['Qty']:.0f}   P/L R$ {trade['PL']:.2f} ({result_word})   "
        f"Hold {trade['Duration']}",
        x=0.07, ha="left", fontsize=12, fontweight="bold", y=0.985
    )
    ax.set_ylabel("Price")
    ax.legend(loc="upper right", fontsize=8, ncol=4, framealpha=0.9)

    volumes = window["Quantity"].fillna(0)
    axv.bar(x, volumes, width=0.66, color="#6b7280", align="center")
    axv.set_ylabel("Qty")

    step = max(1, math.ceil(len(window) / 12))
    ticks = list(range(0, len(window), step))
    if len(window) - 1 not in ticks:
        ticks.append(len(window) - 1)
    labels = [window.iloc[i]["DateTime"].strftime("%H:%M") for i in ticks]
    axv.set_xticks(ticks)
    axv.set_xticklabels(labels, fontsize=8)
    axr.set_xticks(ticks)
    ax.tick_params(labelbottom=False)
    axr.tick_params(labelbottom=False)

    for axis in (axr, ax, axv):
        axis.set_axisbelow(True)
        axis.grid(True, axis="y", alpha=0.18)
        axis.grid(True, axis="x", alpha=0.11)
        axis.margins(x=0.01)

    capture_text = "—" if pd.isna(metrics["capture"]) else f"{metrics['capture']:.0f}%"
    info_line = (
        f"Realized move: {_price_fmt(root, metrics['realized'])} pts     "
        f"MFE: {_price_fmt(root, metrics['mfe'])} pts     "
        f"MAE: {_price_fmt(root, metrics['mae'])} pts     "
        f"Capture of MFE: {capture_text}\n"
        f"MA9: {_price_fmt(root, metrics['ma9'])}     "
        f"MA20: {_price_fmt(root, metrics['ma20'])}     "
        f"MA80: {_price_fmt(root, metrics['ma80'])}     "
        f"VWAP: {_price_fmt(root, metrics['vwap'])}"
    )
    ax.text(0.01, 0.02, info_line, va="bottom", ha="left", fontsize=8,
            family="sans-serif", transform=ax.transAxes,
            bbox=dict(boxstyle="round,pad=0.3", fc="white", ec="#d1d5db", alpha=0.95),
            zorder=10)

    fig.subplots_adjust(left=0.07, right=0.985, top=0.955, bottom=0.055, hspace=0.10)

    return fig


def open_trade_chart(parent, market: pd.DataFrame, trade: pd.Series,
                     on_previous=None, on_next=None,
                     has_previous: bool = False, has_next: bool = False,
                     position_text: str = "",
                     trade_group: pd.DataFrame | None = None, review_panel=None):
    try:
        if trade_group is not None and len(trade_group) > 1:
            fig = _create_group_trade_figure(market, trade, trade_group)
        else:
            fig = create_trade_figure(market, trade)
    except Exception as exc:
        messagebox.showerror("Chart error", str(exc), parent=parent)
        return

    win = tk.Toplevel(parent)
    win.title(
        f"{trade['Ativo']}  |  {trade['EntryDT']:%d/%m/%Y %H:%M:%S}  |  {trade['Side']}  |  P/L R$ {trade['PL']:.2f}")
    win.geometry("1280x960")

    nav = ttk.Frame(win, padding=(8, 6))
    nav.pack(fill=tk.X)
    prev_btn = ttk.Button(nav, text="◀  Previous trade", width=18)
    prev_btn.pack(side=tk.LEFT)
    if on_previous is not None:
        prev_btn.configure(command=lambda: on_previous(win))
    if not has_previous:
        prev_btn.state(["disabled"])

    ttk.Label(nav, text=position_text, anchor=tk.CENTER,
              font=("Segoe UI", 9, "bold")).pack(side=tk.LEFT, expand=True, fill=tk.X)

    next_btn = ttk.Button(nav, text="Next trade  ▶", width=18)
    next_btn.pack(side=tk.RIGHT)
    if on_next is not None:
        next_btn.configure(command=lambda: on_next(win))
    if not has_next:
        next_btn.state(["disabled"])

    _bind_navigation_keys(win, on_previous, on_next, has_previous, has_next)

    chart_area = _chart_area(win, review_panel)
    canvas = FigureCanvasTkAgg(fig, master=chart_area)
    canvas.draw()
    canvas.get_tk_widget().pack(fill=tk.BOTH, expand=True)
    toolbar = NavigationToolbar2Tk(canvas, chart_area)
    toolbar.update()
    win.focus_set()


def _prepare_day(market: pd.DataFrame, session_date) -> pd.DataFrame:
    day = market[market["SessionDate"] == session_date].copy().reset_index(drop=True)
    if day.empty:
        raise ValueError(f"No 1-minute data found for {session_date:%d/%m/%Y}.")

    if "RSI14" not in day.columns:
        day["RSI14"] = _rsi(day["Close"], RSI_PERIOD)
    day["MA80"] = day["Close"].rolling(MA_LONG_PERIOD, min_periods=1).mean()

    typical_price = (day["High"] + day["Low"] + day["Close"]) / 3.0
    weight = day["Quantity"].fillna(0).clip(lower=0)
    day["VWAP"] = (typical_price * weight).cumsum().div(weight.cumsum().replace(0, np.nan)).ffill()
    _add_bollinger_bands(day)
    return day


MARKET_CHART_BARS = 250


def create_market_figure(market: pd.DataFrame | None, instrument: str):
    """Plot the latest bars of a loaded market file, whatever its timeframe or dates."""
    if market is None or market.empty:
        raise ValueError(f"No {instrument} file loaded.")
    day = market.tail(MARKET_CHART_BARS).copy().reset_index(drop=True)
    day["RSI14"] = _rsi(day["Close"], RSI_PERIOD)
    day["MA80"] = day["Close"].rolling(MA_LONG_PERIOD, min_periods=1).mean()
    fig = Figure(figsize=(11.69, 8.27), dpi=FIG_DPI)
    gs = fig.add_gridspec(3, 1, height_ratios=[6, 1, 1], hspace=0.05)
    ax = fig.add_subplot(gs[0])
    axr = fig.add_subplot(gs[1], sharex=ax)
    axv = fig.add_subplot(gs[2], sharex=ax)
    x = np.arange(len(day))
    span = max(day["High"].max() - day["Low"].min(), 1.0)
    ax.vlines(x, day["Low"], day["High"], color="black", linewidth=0.7)
    for i, row in day.iterrows():
        ax.add_patch(Rectangle((i - 0.33, min(row["Open"], row["Close"])), 0.66,
                               max(abs(row["Close"] - row["Open"]), span * 0.00035),
                               facecolor="white" if row["Close"] >= row["Open"] else "black",
                               edgecolor="black", linewidth=0.7))
    for column, label, color in (
        ("MA9", "MA 9", "#d97706"), ("MA20", "MA 20", "#2563eb"), ("MA80", "MA 80", "#111827"),
    ):
        ax.plot(x, day[column], label=label, color=color, linewidth=1.2)
    ax.legend(loc="upper left", fontsize=8, ncol=3)
    ax.set_ylabel("Price")
    axr.plot(x, day["RSI14"], color="#7c3aed", linewidth=1)
    axr.axhline(70, color="#b91c1c", linestyle="--", linewidth=0.8)
    axr.axhline(30, color="#15803d", linestyle="--", linewidth=0.8)
    axr.set_ylim(0, 100)
    axr.set_ylabel("RSI")
    axv.bar(x, day["Quantity"].fillna(0), width=0.66, color="#6b7280")
    axv.set_ylabel("Qty")
    step = max(1, math.ceil(len(day) / 14))
    ticks = list(range(0, len(day), step))
    if len(day) - 1 not in ticks:
        ticks.append(len(day) - 1)
    daily = "TimeText" in day.columns and day["TimeText"].eq("").all()
    multi_day = day["DateTime"].dt.date.nunique() > 1
    fmt = "%d/%m/%y" if daily else "%d/%m/%y %H:%M" if multi_day else "%H:%M"
    axv.set_xticks(ticks, [day.iloc[i]["DateTime"].strftime(fmt) for i in ticks], rotation=45, ha="right", fontsize=8)
    for axis in (ax, axr):
        axis.tick_params(labelbottom=False)
    for axis in (ax, axr, axv):
        axis.grid(True, alpha=0.18)
        axis.set_axisbelow(True)
    first, last = day["DateTime"].iloc[0], day["DateTime"].iloc[-1]
    title_fmt = "%d/%m/%Y" if daily else "%d/%m/%Y %H:%M"
    fig.suptitle(f"{instrument} - {len(day)} bars, {first.strftime(title_fmt)} to {last.strftime(title_fmt)}",
                 fontweight="bold")
    fig.subplots_adjust(left=0.08, right=0.98, top=0.92, bottom=0.14)
    return fig


def open_market_chart(parent, market: pd.DataFrame | None, instrument: str):
    try:
        fig = create_market_figure(market, instrument)
    except ValueError as exc:
        messagebox.showerror("Market chart", str(exc), parent=parent)
        return
    win = tk.Toplevel(parent)
    win.title(f"{instrument} chart")
    win.geometry("1200x850")
    canvas = FigureCanvasTkAgg(fig, master=win)
    canvas.draw()
    canvas.get_tk_widget().pack(fill=tk.BOTH, expand=True)
    toolbar = NavigationToolbar2Tk(canvas, win)
    toolbar.update()


def create_day_figure(market: pd.DataFrame, trades_day: pd.DataFrame, session_date,
                      *, end_dt=None, show_trades: bool = True):
    """Build the day overview chart without creating a Tkinter window."""
    day = _prepare_day(market, session_date)
    if end_dt is not None:
        cutoff = pd.Timestamp(end_dt)
        trimmed = day[day["DateTime"] <= cutoff].reset_index(drop=True)
        if not trimmed.empty:
            day = trimmed
    trades_day = trades_day.sort_values("EntryDT").reset_index(drop=True)
    root = trades_day.iloc[0]["Root"]

    fig = Figure(figsize=(11.69, 8.27), dpi=FIG_DPI)
    if show_trades:
        gs = fig.add_gridspec(6, 1, height_ratios=[9.0, 1.0, 1.0, 1.0, 0.5, 0.9], hspace=0.04)
        ax = fig.add_subplot(gs[0])
        axr = fig.add_subplot(gs[1], sharex=ax)
        axv = fig.add_subplot(gs[2], sharex=ax)
        axp = fig.add_subplot(gs[3], sharex=ax)
        axi = fig.add_subplot(gs[5])
    else:
        gs = fig.add_gridspec(5, 1, height_ratios=[9.0, 1.0, 1.0, 0.5, 0.9], hspace=0.04)
        ax = fig.add_subplot(gs[0])
        axr = fig.add_subplot(gs[1], sharex=ax)
        axv = fig.add_subplot(gs[2], sharex=ax)
        axp = None
        axi = fig.add_subplot(gs[4])
    axi.axis("off")

    n = len(day)
    x = np.arange(n)
    candle_width = 0.66
    ax.vlines(x, day["Low"], day["High"], color="black", linewidth=0.7, zorder=2)
    price_span = max(day["High"].max() - day["Low"].min(), 1.0)
    min_body = price_span * 0.00035
    for i, row in day.iterrows():
        o, c = row["Open"], row["Close"]
        ax.add_patch(Rectangle((i - candle_width / 2, min(o, c)), candle_width,
                               max(abs(c - o), min_body), facecolor="white" if c >= o else "black",
                               edgecolor="black", linewidth=0.6, zorder=3))

    _plot_bollinger_bands(ax, x, day)
    _plot_solange_bands(ax, x, day)
    ax.plot(x, day["MA9"], linewidth=1.1, label="MA 9", color="#d97706")
    ax.plot(x, day["MA20"], linewidth=1.1, label="MA 20", color="#2563eb")
    ax.plot(x, day["MA80"], linewidth=1.1, label="MA 80", color="#111827")
    ax.plot(x, day["VWAP"], linewidth=1.8, label="Daily VWAP", color="yellow")
    ax.plot(x, day["DayHighKnown"], linewidth=0.9, label="Day high", color="#15803d")
    ax.plot(x, day["DayLowKnown"], linewidth=0.9, label="Day low", color="#991b1b")

    if day["PrevHigh"].dropna().size:
        ax.axhline(day["PrevHigh"].dropna().iloc[0], linestyle="--", linewidth=1.0,
                   color="#7e22ce", label="Prev session H/L")
    if day["PrevLow"].dropna().size:
        ax.axhline(day["PrevLow"].dropna().iloc[0], linestyle="--", linewidth=1.0, color="#7e22ce")

    cum = 0.0
    cum_x = [0.0]
    cum_y = [0.0]
    plot_trades = trades_day
    if show_trades:
        if "PositionId" in trades_day.columns:
            rows = []
            for _, grp in trades_day.groupby("PositionId", sort=False):
                grp = grp.sort_values("ExitDT")
                rows.append({
                    "EntryDT": grp["EntryDT"].iloc[0],
                    "ExitDT": grp["ExitDT"].iloc[-1],
                    "EntryPrice": grp["EntryPrice"].iloc[0],
                    "ExitPrice": grp["ExitPrice"].iloc[-1],
                    "Side": grp["Side"].iloc[0],
                    "PL": float(grp["PL"].fillna(0.0).sum()),
                })
            plot_trades = pd.DataFrame(rows)
        label_items = []
        for k, trade in plot_trades.iterrows():
            ex = _fractional_x(day, trade["EntryDT"])
            xx = _fractional_x(day, trade["ExitDT"])
            pl = float(trade["PL"] if pd.notna(trade["PL"]) else 0.0)
            color = "#15803d" if pl > 0 else "#b91c1c" if pl < 0 else "#6b7280"
            long_trade = trade["Side"] == "LONG"
            ax.axvspan(ex, max(xx, ex + 0.3), color=color, alpha=0.07, zorder=0)
            ax.plot([ex, xx], [trade["EntryPrice"], trade["ExitPrice"]], color=color, linewidth=1.8, zorder=5)
            ax.scatter([ex], [trade["EntryPrice"]], s=70, marker="^" if long_trade else "v",
                       color=color, edgecolor="black", linewidth=0.5, zorder=6)
            ax.scatter([xx], [trade["ExitPrice"]], s=55, marker="X",
                       color="#111827", edgecolor="white", linewidth=0.5, zorder=6)
            label_items.append((k + 1, pl, ex, trade["EntryPrice"], color))
            cum += pl
            cum_x.append(xx)
            cum_y.append(cum)
        _place_day_trade_labels(ax, label_items, n)

    low = float(day["Low"].min())
    high = float(day["High"].max())
    pad = max(high - low, 1.0) * 0.05
    top_pad = max(high - low, 1.0) * 0.65 if show_trades else pad
    ax.set_ylim(low - pad, high + top_pad)
    ax.set_ylabel("Price")
    ax.legend(loc="upper left", fontsize=8, ncol=4, framealpha=0.9)

    axr.plot(x, day["RSI14"], linewidth=1.0, color="#7c3aed")
    axr.axhline(70, color="#b91c1c", linewidth=0.8, linestyle="--")
    axr.axhline(30, color="#15803d", linewidth=0.8, linestyle="--")
    axr.set_ylim(0, 100)
    axr.set_ylabel("RSI", fontsize=8)
    axv.bar(x, day["Quantity"].fillna(0), width=0.66, color="#6b7280", align="center")
    axv.set_ylabel("Qty")

    if show_trades and axp is not None:
        cum_x.append(float(n - 1))
        cum_y.append(cum)
        axp.step(cum_x, cum_y, where="post", color="#2563eb", linewidth=1.5)
        axp.axhline(0, color="#374151", linewidth=0.8)
        axp.fill_between(cum_x, cum_y, 0, step="post", alpha=0.12,
                         color="#15803d" if cum >= 0 else "#b91c1c")
        axp.set_ylabel("Cum P/L R$", fontsize=8)

    step = max(1, math.ceil(n / 14))
    ticks = list(range(0, n, step))
    if n - 1 not in ticks:
        ticks.append(n - 1)
    labels = [day.iloc[i]["DateTime"].strftime("%H:%M") for i in ticks]
    bottom_ax = axp if (show_trades and axp is not None) else axv
    bottom_ax.set_xticks(ticks)
    bottom_ax.set_xticklabels(labels, fontsize=8)
    hide_axes = (axr, ax, axv) if (show_trades and axp is not None) else (axr, ax)
    for a in hide_axes:
        a.tick_params(labelbottom=False)
    all_axes = (axr, ax, axv, axp) if (show_trades and axp is not None) else (axr, ax, axv)
    for a in all_axes:
        a.set_axisbelow(True)
        a.grid(True, axis="y", alpha=0.18)
        a.grid(True, axis="x", alpha=0.11)
        a.margins(x=0.01)

    if show_trades:
        net = float(plot_trades["PL"].sum())
        wins = int((plot_trades["PL"] > 0).sum())
        losses = int((plot_trades["PL"] < 0).sum())
        fig.suptitle(f"{session_date:%A %d/%m/%Y}   {len(plot_trades)} trades   Net R$ {net:.2f}   ({wins}W / {losses}L)",
                     x=0.07, ha="left", fontsize=12, fontweight="bold", y=0.985)
        axi.text(0.01, 0.55,
                 f"Best trade: R$ {float(plot_trades['PL'].max()):.2f}     "
                 f"Worst trade: R$ {float(plot_trades['PL'].min()):.2f}     "
                 f"Day high: {_price_fmt(root, high)}     Day low: {_price_fmt(root, low)}",
                 va="center", ha="left", fontsize=9.2, transform=axi.transAxes)
    else:
        fig.suptitle(f"{session_date:%A %d/%m/%Y}   {root}   Open to Close",
                     x=0.07, ha="left", fontsize=12, fontweight="bold", y=0.985)
        axi.text(0.01, 0.55,
                 f"Day high: {_price_fmt(root, high)}     Day low: {_price_fmt(root, low)}",
                 va="center", ha="left", fontsize=9.2, transform=axi.transAxes)
    fig.subplots_adjust(left=0.07, right=0.985, top=0.955, bottom=0.05, hspace=0.10)
    return fig


def open_day_chart(parent, market: pd.DataFrame, trades_day: pd.DataFrame, session_date,
                   on_previous=None, on_next=None,
                   has_previous: bool = False, has_next: bool = False,
                   position_text: str = ""):
    try:
        day = _prepare_day(market, session_date)
    except Exception as exc:
        messagebox.showerror("Chart error", str(exc), parent=parent)
        return

    trades_day = trades_day.sort_values("EntryDT").reset_index(drop=True)
    root = trades_day.iloc[0]["Root"]

    win = tk.Toplevel(parent)
    net = float(trades_day["PL"].sum())
    win.title(f"{session_date:%d/%m/%Y}  |  {len(trades_day)} trades  |  Net R$ {net:.2f}")
    win.geometry("1400x980")

    nav = ttk.Frame(win, padding=(8, 6))
    nav.pack(fill=tk.X)
    prev_btn = ttk.Button(nav, text="◀  Previous day", width=18)
    prev_btn.pack(side=tk.LEFT)
    if on_previous is not None:
        prev_btn.configure(command=lambda: on_previous(win))
    if not has_previous:
        prev_btn.state(["disabled"])

    ttk.Label(nav, text=position_text, anchor=tk.CENTER,
              font=("Segoe UI", 9, "bold")).pack(side=tk.LEFT, expand=True, fill=tk.X)

    next_btn = ttk.Button(nav, text="Next day  ▶", width=18)
    next_btn.pack(side=tk.RIGHT)
    if on_next is not None:
        next_btn.configure(command=lambda: on_next(win))
    if not has_next:
        next_btn.state(["disabled"])

    if on_previous is not None and has_previous:
        win.bind("<Left>", lambda _e: on_previous(win))
    if on_next is not None and has_next:
        win.bind("<Right>", lambda _e: on_next(win))

    fig = Figure(figsize=(14, 9.5), dpi=FIG_DPI)
    # Extra blank row between the time axis and the summary text.
    gs = fig.add_gridspec(
        6, 1, height_ratios=[9.0, 1.0, 1.0, 1.0, 0.5, 0.9], hspace=0.04
    )
    ax = fig.add_subplot(gs[0])
    axr = fig.add_subplot(gs[1], sharex=ax)
    axv = fig.add_subplot(gs[2], sharex=ax)
    axp = fig.add_subplot(gs[3], sharex=ax)
    axi = fig.add_subplot(gs[5])
    axi.axis("off")

    n = len(day)
    x = np.arange(n)
    candle_width = 0.66

    axr.plot(x, day["RSI14"], linewidth=1.0, color="#7c3aed")
    axr.axhline(70, color="#b91c1c", linewidth=0.8, linestyle="--")
    axr.axhline(30, color="#15803d", linewidth=0.8, linestyle="--")
    axr.set_ylim(0, 100)
    axr.set_ylabel("RSI", fontsize=8)
    axr.tick_params(axis="y", labelsize=8)

    price_span = max(day["High"].max() - day["Low"].min(), 1.0)
    min_body = price_span * 0.00035
    ax.vlines(x, day["Low"], day["High"], color="black", linewidth=0.7, zorder=2)
    for i, row in day.iterrows():
        o, c = row["Open"], row["Close"]
        face = "white" if c >= o else "black"
        ax.add_patch(Rectangle((i - candle_width / 2, min(o, c)), candle_width,
                               max(abs(c - o), min_body),
                               facecolor=face, edgecolor="black", linewidth=0.6, zorder=3))

    _plot_bollinger_bands(ax, x, day)
    _plot_solange_bands(ax, x, day)
    ax.plot(x, day["MA9"], linewidth=1.1, label="MA 9", color="#d97706")
    ax.plot(x, day["MA20"], linewidth=1.1, label="MA 20", color="#2563eb")
    ax.plot(x, day["MA80"], linewidth=1.1, label="MA 80", color="#111827")
    ax.plot(x, day["VWAP"], linewidth=1.8, label="Daily VWAP", color="yellow")
    ax.plot(x, day["DayHighKnown"], linewidth=0.9, label="Day high", color="#15803d")
    ax.plot(x, day["DayLowKnown"], linewidth=0.9, label="Day low", color="#991b1b")

    prev_high = day["PrevHigh"].dropna()
    prev_low = day["PrevLow"].dropna()
    if not prev_high.empty:
        ax.axhline(prev_high.iloc[0], linestyle="--", linewidth=1.0, color="#7e22ce", label="Prev session H/L")
    if not prev_low.empty:
        ax.axhline(prev_low.iloc[0], linestyle="--", linewidth=1.0, color="#7e22ce")

    cum = 0.0
    cum_x = [0.0]
    cum_y = [0.0]
    label_items = []
    for k, t in trades_day.iterrows():
        ex = _fractional_x(day, t["EntryDT"])
        xx = _fractional_x(day, t["ExitDT"])
        pl = float(t["PL"]) if pd.notna(t["PL"]) else 0.0
        color = "#15803d" if pl > 0 else "#b91c1c" if pl < 0 else "#6b7280"
        long_trade = t["Side"] == "LONG"

        ax.axvspan(ex, max(xx, ex + 0.3), color=color, alpha=0.07, zorder=0)
        ax.plot([ex, xx], [t["EntryPrice"], t["ExitPrice"]],
                color=color, linewidth=1.8, zorder=5)
        ax.scatter([ex], [t["EntryPrice"]], s=70, marker="^" if long_trade else "v",
                   color=color, edgecolor="black", linewidth=0.5, zorder=6)
        ax.scatter([xx], [t["ExitPrice"]], s=55, marker="X",
                   color="#111827", edgecolor="white", linewidth=0.5, zorder=6)
        label_items.append((k + 1, pl, ex, t["EntryPrice"], color))

        cum += pl
        cum_x.append(xx)
        cum_y.append(cum)
    _place_day_trade_labels(ax, label_items, n)

    low = float(day["Low"].min())
    high = float(day["High"].max())
    pad = max(high - low, 1.0) * 0.05
    ax.set_ylim(low - pad, high + max(high - low, 1.0) * 0.65)
    ax.set_ylabel("Price")
    ax.legend(loc="upper left", fontsize=8, ncol=4, framealpha=0.9)

    axv.bar(x, day["Quantity"].fillna(0), width=0.66, color="#6b7280", align="center")
    axv.set_ylabel("Qty")

    cum_x.append(float(n - 1))
    cum_y.append(cum)
    axp.step(cum_x, cum_y, where="post", color="#2563eb", linewidth=1.5)
    axp.axhline(0, color="#374151", linewidth=0.8)
    axp.fill_between(cum_x, cum_y, 0, step="post", alpha=0.12,
                     color="#15803d" if cum >= 0 else "#b91c1c")
    axp.set_ylabel("Cum P/L R$", fontsize=8)
    axp.tick_params(axis="y", labelsize=8)

    step = max(1, math.ceil(n / 14))
    ticks = list(range(0, n, step))
    if n - 1 not in ticks:
        ticks.append(n - 1)
    labels = [day.iloc[i]["DateTime"].strftime("%H:%M") for i in ticks]
    axp.set_xticks(ticks)
    axp.set_xticklabels(labels, fontsize=8)
    for a in (axr, ax, axv):
        a.tick_params(labelbottom=False)
    for a in (axr, ax, axv, axp):
        a.set_axisbelow(True)
        a.grid(True, axis="y", alpha=0.18)
        a.grid(True, axis="x", alpha=0.11)
        a.margins(x=0.01)

    wins = int((trades_day["PL"] > 0).sum())
    losses = int((trades_day["PL"] < 0).sum())
    best = float(trades_day["PL"].max())
    worst = float(trades_day["PL"].min())
    fig.suptitle(
        f"{session_date:%A %d/%m/%Y}   {len(trades_day)} trades   "
        f"Net R$ {net:.2f}   ({wins}W / {losses}L)",
        x=0.07, ha="left", fontsize=12, fontweight="bold", y=0.985,
    )
    info = (f"Best trade: R$ {best:.2f}     Worst trade: R$ {worst:.2f}     "
            f"Day high: {_price_fmt(root, high)}     Day low: {_price_fmt(root, low)}")
    axi.text(0.01, 0.55, info, va="center", ha="left", fontsize=9.2, transform=axi.transAxes)

    fig.subplots_adjust(left=0.07, right=0.985, top=0.955, bottom=0.05, hspace=0.10)
    canvas = FigureCanvasTkAgg(fig, master=win)
    canvas.draw()
    canvas.get_tk_widget().pack(fill=tk.BOTH, expand=True)
    toolbar = NavigationToolbar2Tk(canvas, win)
    toolbar.update()
    win.focus_set()


def _runs(mask):
    out, start = [], None
    for i, v in enumerate(mask):
        if v and start is None:
            start = i
        if not v and start is not None:
            out.append((start, i))
            start = None
    if start is not None:
        out.append((start, len(mask)))
    return out


def _bind_navigation_keys(win, on_previous, on_next, has_previous, has_next):
    def navigate(event, callback):
        if event.widget.winfo_class() not in ("Entry", "TEntry", "TCombobox", "Text"):
            callback(win)

    if on_previous is not None and has_previous:
        win.bind("<Left>", lambda event: navigate(event, on_previous))
    if on_next is not None and has_next:
        win.bind("<Right>", lambda event: navigate(event, on_next))


def _chart_area(win, review_panel):
    body = ttk.Frame(win)
    body.pack(fill=tk.BOTH, expand=True)
    if review_panel is not None:
        review_panel(win, body)
    chart = ttk.Frame(body)
    chart.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
    return chart


def _add_nav_bar(win, on_previous, on_next, has_previous, has_next, position_text, noun="trade"):
    nav = ttk.Frame(win, padding=(8, 6))
    nav.pack(fill=tk.X)
    prev_btn = ttk.Button(nav, text=f"◀  Previous {noun}", width=18)
    prev_btn.pack(side=tk.LEFT)
    if on_previous is not None:
        prev_btn.configure(command=lambda: on_previous(win))
    if not has_previous:
        prev_btn.state(["disabled"])
    ttk.Label(nav, text=position_text, anchor=tk.CENTER,
              font=("Segoe UI", 9, "bold")).pack(side=tk.LEFT, expand=True, fill=tk.X)
    next_btn = ttk.Button(nav, text=f"Next {noun}  ▶", width=18)
    next_btn.pack(side=tk.RIGHT)
    if on_next is not None:
        next_btn.configure(command=lambda: on_next(win))
    if not has_next:
        next_btn.state(["disabled"])
    _bind_navigation_keys(win, on_previous, on_next, has_previous, has_next)


FLOW_COLORS = {1: "#15803d", -1: "#b91c1c", 2: "#c026d3", -2: "#0891b2"}


def _flow_state(bars: pd.DataFrame, bar_sec: float) -> pd.Series:
    """Classify aggressive flow against price over a rolling window.

    +1 buyers dominate and price rose (confirmed)   -1 sellers dominate and price fell (confirmed)
    +2 buyers dominate but price did NOT rise (absorbed, bearish)
    -2 sellers dominate but price did NOT fall (absorbed, bullish)
     0 no clear flow (net delta below FLOW_MIN_Z standard deviations)
    """
    n = max(1, round(config.EFFORT_WINDOW_SEC / bar_sec))
    norm = max(n * 2, round(config.EFFORT_NORM_SEC / bar_sec))
    delta = bars["Delta"].rolling(n, min_periods=1).sum()
    move = bars["Close"] - bars["Close"].shift(n).fillna(bars["Open"].iloc[0])
    z_delta = (delta / delta.rolling(norm, min_periods=n).std().replace(0, np.nan)).fillna(0.0)
    z_move = (move / move.rolling(norm, min_periods=n).std().replace(0, np.nan)).fillna(0.0)
    thr = config.FLOW_MIN_Z
    buy, sell = z_delta >= thr, z_delta <= -thr
    state = pd.Series(0, index=bars.index)
    state[buy & (z_move >= thr)] = 1
    state[buy & (z_move <= 0)] = 2
    state[sell & (z_move <= -thr)] = -1
    state[sell & (z_move >= 0)] = -2
    return state


def _plot_aggr_vol(axv, x, buy_vol, sell_vol) -> None:
    """Plot buy/sell aggressive volume on a square-root scale with spike highlighting."""
    buy = np.maximum(np.asarray(buy_vol, dtype=float), 0.0)
    sell = np.maximum(np.asarray(sell_vol, dtype=float), 0.0)
    combined = np.concatenate([buy[buy > 0], sell[sell > 0]])
    thr = max(float(np.nanpercentile(combined, 95)), 1000.0) if combined.size else 1000.0

    buy_colors = np.where(buy >= thr, "#22c55e", "#15803d")
    sell_colors = np.where(sell >= thr, "#f97316", "#b91c1c")
    axv.bar(x, np.sqrt(buy), width=0.85, color=buy_colors)
    axv.bar(x, -np.sqrt(sell), width=0.85, color=sell_colors)
    axv.axhline(0, color="#374151", linewidth=0.6)
    axv.set_ylabel("Aggr vol", fontsize=8)
    axv.yaxis.set_major_formatter(
        lambda val, _pos: f"{'-' if val < 0 else ''}{int(round(val * val))}"
    )


def _plot_flow_state(ax, x, state) -> None:
    state = np.asarray(state)
    ax.axhline(0, color="#374151", linewidth=0.6)
    heights = np.where(state > 0, 1, np.where(state < 0, -1, 0))
    colors = [FLOW_COLORS.get(int(s), "#9ca3af") for s in state]
    ax.bar(x, heights, width=0.85, color=colors)
    ax.set_ylim(-1.4, 1.4)
    ax.set_yticks([-1, 0, 1])
    ax.set_yticklabels(["Sell", "", "Buy"], fontsize=7)
    ax.set_ylabel("Flow vs price", fontsize=8)
    ax.legend(handles=[
        Patch(color=FLOW_COLORS[1], label="Buying, price up"),
        Patch(color=FLOW_COLORS[-1], label="Selling, price down"),
        Patch(color=FLOW_COLORS[2], label="Buying absorbed"),
        Patch(color=FLOW_COLORS[-2], label="Selling absorbed"),
    ], loc="upper left", ncol=4, fontsize=6, framealpha=0.8, handlelength=1)


def _calc_rsi(close: pd.Series, period: int) -> pd.Series:
    delta = close.diff()
    mp = min(period, 2)
    gains = delta.clip(lower=0).ewm(alpha=1 / period, adjust=False, min_periods=mp).mean()
    losses = (-delta.clip(upper=0)).ewm(alpha=1 / period, adjust=False, min_periods=mp).mean()
    rsi = 100 * gains.div(gains + losses)
    return rsi.mask((gains == 0) & (losses == 0), 50)


def _scalp_oscillators(bars: pd.DataFrame, bar_sec: float = 15.0) -> pd.DataFrame:
    # Ignore leading empty bars whose prices were backfilled from a later tick.
    valid = bars["Ticks"].gt(0).cummax()
    close = bars["Close"].where(valid)
    high = bars["High"].where(valid).rolling(RSI_PERIOD, min_periods=RSI_PERIOD).max()
    low = bars["Low"].where(valid).rolling(RSI_PERIOD, min_periods=RSI_PERIOD).min()
    williams_raw = -100 * (high - close).div((high - low).replace(0, np.nan))
    williams = williams_raw.ewm(span=3, adjust=False, min_periods=1).mean()

    dt_idx = pd.DatetimeIndex(bars["DateTime"])
    close_dt = pd.Series(close.values, index=dt_idx).dropna()
    rsi_cols = {}
    for label, rule in (("RSI_1m", "1min"), ("RSI_5m", "5min"), ("RSI_15m", "15min")):
        if close_dt.empty:
            rsi_cols[label] = pd.Series(np.nan, index=bars.index)
        else:
            tf_close = close_dt.resample(rule).last().dropna()
            tf_rsi = _calc_rsi(tf_close, RSI_PERIOD)
            rsi_cols[label] = tf_rsi.reindex(dt_idx, method="ffill").to_numpy()

    return bars.assign(
        RSI_1m=rsi_cols["RSI_1m"],
        RSI_5m=rsi_cols["RSI_5m"],
        RSI_15m=rsi_cols["RSI_15m"],
        WilliamsR=williams,
    )


def _plot_scalp_oscillators(ax_rsi, ax_wr, x, bars):
    ax_rsi.plot(x, bars["RSI_1m"], color="#a855f7", linewidth=0.9, label="RSI 1m")
    ax_rsi.plot(x, bars["RSI_5m"], color="#2563eb", linewidth=1.1, label="RSI 5m")
    ax_rsi.plot(x, bars["RSI_15m"], color="#111827", linewidth=1.2, label="RSI 15m")
    for level in (30, 70):
        ax_rsi.axhline(level, color="#6b7280", linewidth=0.7, linestyle="--")
    ax_rsi.set_ylim(0, 100)
    ax_rsi.set_yticks([30, 70])
    ax_rsi.set_ylabel("RSI", fontsize=8)
    ax_rsi.legend(loc="upper left", fontsize=7, ncol=3, framealpha=0.8)

    ax_wr.plot(x, bars["WilliamsR"], color="#d97706", linewidth=1.0, label="Williams %R (3 EMA)")
    for level in (-80, -20):
        ax_wr.axhline(level, color="#6b7280", linewidth=0.7, linestyle="--")
    ax_wr.set_ylim(-100, 0)
    ax_wr.set_yticks([-80, -20])
    ax_wr.set_ylabel("%R", fontsize=8)
    ax_wr.legend(loc="upper left", fontsize=7, framealpha=0.8)


class _ScalpTimeLocator(Locator):
    def __init__(self, count):
        super().__init__()
        self.count = count

    def __call__(self):
        start, end = sorted(self.axis.get_view_interval())
        bins = max(1, min(12, int(self.axis.axes.bbox.width / (0.65 * self.axis.figure.dpi))))
        ticks = MaxNLocator(nbins=bins, integer=True, min_n_ticks=1).tick_values(start - 0.5, end - 0.5)
        return ticks[(ticks >= 0) & (ticks < self.count)
                     & (ticks + 0.5 >= start) & (ticks + 0.5 <= end)] + 0.5


def _set_scalp_time_labels(ax, bars):
    times = bars["DateTime"].dt.strftime("%H:%M:%S").tolist()
    ax.xaxis.set_major_locator(_ScalpTimeLocator(len(times)))
    ax.xaxis.set_major_formatter(FuncFormatter(
        lambda value, _: times[int(round(value - 0.5))]
        if 0 <= int(round(value - 0.5)) < len(times) else ""
    ))
    ax.tick_params(axis="x", labelsize=8, labelrotation=45)
    for label in ax.get_xticklabels():
        label.set_horizontalalignment("right")
        label.set_rotation_mode("anchor")


def _entry_volatility(bars: pd.DataFrame, entry_dt, bar_sec: float):
    """Compare the last 60 seconds of ranges with the preceding 15 minutes."""
    interval = _reference_bar_seconds()
    if bar_sec != 1 or 60 % interval or 900 % interval:
        return None, None

    entry = pd.Timestamp(entry_dt)
    boundary = entry.floor(f"{interval}s")
    reference = _reference_bars(bars, interval)
    if reference.empty:
        return None, None

    history = reference[
        (reference["SessionDate"] == entry.normalize())
        & (reference["DateTime"] <= boundary)
    ].set_index("DateTime")
    history["Range"] = history["High"] - history["Low"]
    average_bars = 60 // interval
    lookback_bars = 900 // interval
    current = history.loc[
        history.index > boundary - pd.Timedelta(seconds=60)
    ]["Range"].tail(average_bars)
    if len(current) != average_bars or current.isna().any():
        return None, None

    average = float(current.mean())
    baseline = history.loc[
        (history.index > boundary - pd.Timedelta(seconds=960))
        & (history.index <= boundary - pd.Timedelta(seconds=60))
    ]["Range"].tail(lookback_bars)
    if len(baseline) != lookback_bars or baseline.isna().any():
        return average, None

    baseline_averages = baseline.rolling(average_bars, min_periods=average_bars).mean().dropna()
    percentile = 100.0 * (
        (baseline_averages < average).sum()
        + 0.5 * (baseline_averages == average).sum()
    ) / len(baseline_averages)
    return average, float(percentile)


def _entry_volatility_text(bars: pd.DataFrame, entry_dt, bar_sec: float) -> str:
    average, percentile = _entry_volatility(bars, entry_dt, bar_sec)
    average_text = f"{average:.1f} pts" if average is not None else "N/A"
    percentile_text = f"{percentile:.0f}" if percentile is not None else "N/A"
    return f"Avg candle rng: {average_text}   15min Volty %tile: {percentile_text}"


def _flow_summary_lines(bars: pd.DataFrame, trade: pd.Series, bar_sec: float):
    entry = pd.Timestamp(trade["EntryDT"])
    entry_bar = entry.floor(pd.Timedelta(seconds=bar_sec))
    sign = 1 if trade["Side"] == "LONG" else -1
    before = bars[bars["DateTime"] < entry_bar]
    if before.empty:
        return ["No flow data before entry."]

    def window(sec):
        return before[before["DateTime"] >= entry_bar - pd.Timedelta(seconds=sec)]

    d10, d30, d60 = (float(window(s)["Delta"].sum()) for s in (10, 30, 60))
    verdict = "WITH" if sign * d30 > 0 else "AGAINST" if sign * d30 < 0 else "NEUTRAL to"

    avg30 = bars["Qty"].sum() / max(len(bars) * bar_sec / 30.0, 1.0)
    pace = float(window(30)["Qty"].sum()) / avg30 if avg30 > 0 else float("nan")

    w30 = window(30)
    flags = []
    if w30["BullS"].any(): flags.append("selling absorbed (5s)")
    if w30["BearS"].any(): flags.append("buying absorbed (5s)")
    if w30["BullL"].any(): flags.append("accumulation (60s)")
    if w30["BearL"].any(): flags.append("distribution (60s)")
    flags_text = ", ".join(flags) if flags else "none"

    if not config.SHOW_FLOW_TEXT:
        return []
    return [
        f"Delta before entry:  10s {d10:+,.0f}   30s {d30:+,.0f}   60s {d60:+,.0f}   "
        f"-> 30s flow is {verdict} your {trade['Side']}",
        f"Cum delta at entry: {float(before['CumDelta'].iloc[-1]):+,.0f}     "
        f"Tape pace (30s): x{pace:.1f} of average     Absorption in last 30s: {flags_text}",
    ]


def create_scalp_figure(trade: pd.Series, bars: pd.DataFrame, view_start, view_end,
                        tick_size: float, group: pd.DataFrame | None = None,
                        include_trade_labels: bool = False):
    """Build a grouped scalp trade chart without creating a Tkinter window."""
    import textwrap

    bar_sec = float((bars["DateTime"].iloc[1] - bars["DateTime"].iloc[0]).total_seconds())
    bars = _add_bollinger_bands(
        _scalp_oscillators(bars.assign(FlowState=_flow_state(bars, bar_sec)), bar_sec)
    )
    v = bars[(bars["DateTime"] >= view_start) & (bars["DateTime"] < view_end)].reset_index(drop=True)
    if v.empty:
        raise ValueError("No tick data in the selected trade window.")

    legs = group.copy() if group is not None and len(group) > 0 else pd.DataFrame([trade])
    legs["PL"] = pd.to_numeric(legs["PL"], errors="coerce").fillna(0.0)
    legs = legs.sort_values("ExitDT").reset_index(drop=True)

    root = trade["Root"]
    side = trade["Side"]
    long_trade = side == "LONG"
    entry_dt = pd.Timestamp(legs["EntryDT"].min())
    entry_px = float(legs["EntryPrice"].iloc[0])
    last_exit = pd.Timestamp(legs["ExitDT"].max())
    n_legs = len(legs)
    total_pl = float(legs["PL"].sum())

    legs["_sec"] = legs["ExitDT"].dt.floor("s")
    exits = (legs.groupby(["_sec", "ExitPrice"], sort=False)
             .agg(n=("PL", "size"), pl=("PL", "sum"), first=("ExitDT", "min"))
             .reset_index().sort_values("first").reset_index(drop=True))

    fig = Figure(figsize=FIGSIZE, dpi=config.FIG_DPI)
    if include_trade_labels:
        gs = fig.add_gridspec(4, 1, height_ratios=[0.8, 9.0, 1.0, 1.0], hspace=0.04)
        ax_labels = fig.add_subplot(gs[0])
        offset = 1
    else:
        gs = fig.add_gridspec(4, 1, height_ratios=[9.0, 1.0, 1.0, 0.6], hspace=0.04)
        offset = 0
    ax = fig.add_subplot(gs[offset])
    axv = fig.add_subplot(gs[offset + 1], sharex=ax)
    axc = fig.add_subplot(gs[offset + 2], sharex=ax)
    if not include_trade_labels:
        axi = fig.add_subplot(gs[3])
        axi.axis("off")

    n = len(v)
    x = np.arange(n) + 0.5

    def xpos(dt):
        return (pd.Timestamp(dt) - view_start).total_seconds() / bar_sec

    span = max(v["High"].max() - v["Low"].min(), tick_size)
    min_body = max(span * 0.002, tick_size * 0.15)
    w = 0.7
    ax.vlines(x, v["Low"], v["High"], color="black", linewidth=0.7, zorder=2)
    for i in range(n):
        o, c = v.at[i, "Open"], v.at[i, "Close"]
        ax.add_patch(Rectangle((x[i] - w / 2, min(o, c)), w, max(abs(c - o), min_body),
                               facecolor="white" if c >= o else "black",
                               edgecolor="black", linewidth=0.5, zorder=3))

    bb_line = _plot_bollinger_bands(ax, x, v)
    _plot_solange_bands(ax, x, v)
    vwap_line, = ax.plot(x, v["VWAP"], color="#d4a000", linewidth=1.8, label="Daily VWAP")

    if config.SHOW_ABSORPTION_BANDS:
        for s, e in _runs(v["BullS"].values):
            for a in (ax, axv):
                a.axvspan(s, e, color="#0891b2", alpha=0.13, zorder=0)
        for s, e in _runs(v["BearS"].values):
            for a in (ax, axv):
                a.axvspan(s, e, color="#c026d3", alpha=0.13, zorder=0)
        for s, e in _runs(v["BullL"].values):
            ax.axvspan(s, e, ymin=0.95, ymax=1.0, color="#0891b2", alpha=0.55, zorder=1)
        for s, e in _runs(v["BearL"].values):
            ax.axvspan(s, e, ymin=0.95, ymax=1.0, color="#c026d3", alpha=0.55, zorder=1)

    legend_handles = [vwap_line, bb_line]
    if config.SHOW_ABSORPTION_BANDS:
        legend_handles += [
            Patch(color="#0891b2", alpha=0.4, label="Selling absorbed (bullish)"),
            Patch(color="#c026d3", alpha=0.4, label="Buying absorbed (bearish)"),
        ]
    ax.legend(handles=legend_handles, loc="upper left", fontsize=8, framealpha=0.9)

    entry_color = "#15803d" if long_trade else "#b91c1c"
    ex = xpos(entry_dt)
    exit_xs = []
    for k, exit_row in exits.iterrows():
        xx = xpos(exit_row["first"])
        exit_xs.append(xx)
        pl = float(exit_row["pl"])
        col = "#15803d" if pl > 0 else "#b91c1c" if pl < 0 else "#6b7280"
        px = float(exit_row["ExitPrice"])
        ax.plot([ex, xx], [entry_px, px], color=col, linewidth=1.8, zorder=5)
        ax.scatter([xx], [px], s=75, marker="X", color="#111827", edgecolor="white", linewidth=0.6, zorder=6)

    ax.scatter([ex], [entry_px], s=130, marker="^" if long_trade else "v",
               color=entry_color, edgecolor="black", linewidth=0.7, zorder=7)
    if include_trade_labels:
        entry_text = (
            f"ENTRY {_ts_ms(entry_dt)}  {_price_fmt(root, entry_px)}"
            + (f"   ({n_legs} contracts)" if n_legs > 1 else "")
            + f"\n{_entry_volatility_text(bars, entry_dt, bar_sec)}"
        )
        _add_scalp_trade_labels(
            fig, gs, (ax_labels, ax, axv, axc), exits, root, xpos,
            entry_text, entry_dt, entry_px, entry_color,
        )

    lo = min(float(v["Low"].min()), entry_px, float(exits["ExitPrice"].min()))
    hi = max(float(v["High"].max()), entry_px, float(exits["ExitPrice"].max()))
    if v["VWAP"].notna().any():
        lo = min(lo, float(v["VWAP"].min()))
        hi = max(hi, float(v["VWAP"].max()))
    pad = max(hi - lo, tick_size) * 0.08
    ax.set_ylim(lo - pad - (hi - lo) * 0.22, hi + pad)
    ax.set_ylabel("Price")

    axq = ax.twinx()
    axq.bar(x, v["Qty"], width=0.85, color="#6b7280", alpha=0.45, zorder=0)
    axq.set_ylim(0, max(float(v["Qty"].max()), 1.0) / 0.18)
    axq.axis("off")
    _plot_aggr_vol(axv, x, v["BuyVol"], v["SellVol"])
    axc.plot(x, v["CumDelta"], color="#2563eb", linewidth=1.0)
    axc.axhline(0, color="#374151", linewidth=0.6)
    axc.set_ylabel("Cum delta", fontsize=8)

    for a in (ax, axv, axc):
        a.axvline(ex, color=entry_color, linewidth=1.0, linestyle=":")
        for xx in exit_xs:
            a.axvline(xx, color="#111827", linewidth=0.7, linestyle=":")
        a.set_axisbelow(True)
        a.grid(True, axis="y", alpha=0.18)
        a.grid(True, axis="x", alpha=0.11)
        a.margins(x=0.005)
        a.tick_params(axis="y", labelsize=8)
    for a in (ax, axv):
        a.tick_params(labelbottom=False)

    step = max(1, int(round(15 / bar_sec)))
    ticks = list(range(0, n, step))
    axc.set_xticks([t + 0.5 for t in ticks])
    axc.set_xticklabels([v.iloc[t]["DateTime"].strftime("%H:%M:%S") for t in ticks], fontsize=8)

    result_word = "WIN" if total_pl > 0 else "LOSS" if total_pl < 0 else "FLAT"
    hold_sec = (last_exit - entry_dt).total_seconds()
    fig.suptitle(
        f"{trade['Ativo']}  {entry_dt:%d/%m/%Y}   {side}   Qty {n_legs}   "
        f"P/L R$ {total_pl:.2f} ({result_word})   Entry {_ts_ms(entry_dt)}  "
        f"Last exit {_ts_ms(last_exit)}  Hold {hold_sec:.0f}s",
        x=0.07, ha="left", fontsize=10, fontweight="bold", y=0.985,
    )
    flow_trade = trade.copy()
    flow_trade["EntryDT"] = entry_dt
    lines = _flow_summary_lines(bars, flow_trade, bar_sec) if config.SHOW_FLOW_TEXT else []
    top = 0.955
    if lines:
        wrapped = [part for line in lines for part in textwrap.wrap(
            line, width=70 if include_trade_labels else 105,
            break_long_words=False, break_on_hyphens=False,
        )]
        fig.text(0.07, 0.958, "\n".join(wrapped), va="top", ha="left", fontsize=8)
        top = 0.958 - len(wrapped) * 10 / (fig.get_figheight() * 72) - 0.01
    fig.subplots_adjust(left=0.07, right=0.985, top=top, bottom=0.05)
    return fig


class _ScalpLabelLayout(Artist):
    """Lay out the label band before axes render, using current window dimensions."""

    def __init__(self, fig, grid, axes, labels, connectors):
        super().__init__()
        self.fig = fig
        self.grid = grid
        self.panel_axes = axes
        self.labels = labels
        self.connectors = connectors
        self.set_zorder(-10)
        self.set_in_layout(False)

    def draw(self, renderer):
        label_ax = self.panel_axes[0]
        width = label_ax.bbox.width
        gap = renderer.points_to_pixels(6)
        padding = [renderer.points_to_pixels(text.get_fontsize() * pad)
                   for text, pad in self.labels]
        sizes = [
            (text.get_window_extent(renderer).width + 2 * pad,
             text.get_window_extent(renderer).height + 2 * pad)
            for (text, _), pad in zip(self.labels, padding)
        ]
        entry_width, entry_height = sizes[0]
        right_start = gap + entry_width + gap
        row_x = right_start
        row_y = gap
        row_height = 0.0
        positions = [(gap, gap)]

        for box_width, box_height in sizes[1:]:
            if row_x + box_width + gap > width:
                if row_height:
                    row_y += row_height + gap
                elif row_y == gap:
                    row_y += entry_height + gap
                row_x = right_start if right_start + box_width + gap <= width else gap
                row_height = 0.0
            positions.append((row_x, row_y))
            row_x += box_width + gap
            row_height = max(row_height, box_height)

        height = max(gap + entry_height, row_y + row_height) + gap
        params = self.grid.get_subplot_params(self.fig)
        rows = len(self.panel_axes)
        available = ((params.top - params.bottom) * self.fig.bbox.height
                     * rows / (rows + params.hspace * (rows - 1)))
        height = min(height, available * 0.8)
        other_ratios = list(self.grid.get_height_ratios()[1:])
        ratios = [height * sum(other_ratios) / (available - height), *other_ratios]
        self.grid.set_height_ratios(ratios)
        for i, axis in enumerate(self.panel_axes):
            axis.set_position(self.grid[i].get_position(self.fig))

        for ((text, _), connector, (left, top), (box_width, box_height), pad) in zip(
                self.labels, self.connectors, positions, sizes, padding):
            text.set_position(((left + pad) / width, 1 - (top + pad) / height))
            connector.xy1 = ((left + box_width / 2) / width, 1 - (top + box_height) / height)


def _add_scalp_trade_labels(fig, grid, axes, exits, root, xpos, entry_text, entry_dt, entry_px, entry_color):
    label_ax, ax = axes[:2]
    label_ax.set_axis_off()
    label_ax.set_zorder(2)
    labels = []
    connectors = []

    def add_label(label, color, size, pad, target, bold=False):
        text = label_ax.text(
            0, 1, label, transform=label_ax.transAxes, ha="left", va="top",
            fontsize=size, fontweight="bold" if bold else "normal",
            color="#111827",
            bbox=dict(boxstyle=f"round,pad={pad}", fc="white", ec=color, alpha=0.95),
        )
        connector = ConnectionPatch(
            xyA=(0, 0), coordsA=label_ax.transAxes, xyB=target, coordsB=ax.transData,
            arrowstyle="-", linewidth=1.0 if bold else 0.8, color=color, zorder=8,
        )
        ax.add_artist(connector)
        labels.append((text, pad))
        connectors.append(connector)

    add_label(entry_text, entry_color, 9, 0.25, (xpos(entry_dt), entry_px), bold=True)
    for _, e in exits.iterrows():
        pl = float(e["pl"])
        color = "#15803d" if pl > 0 else "#b91c1c" if pl < 0 else "#6b7280"
        px = float(e["ExitPrice"])
        cnt = f"x{int(e['n'])}  " if e["n"] > 1 else ""
        label = f"{cnt}{_ts_ms(e['first'])}  {_price_fmt(root, px)}  ({pl:+.2f})"
        add_label(label, color, 8, 0.2, (xpos(e["first"]), px))

    fig.add_artist(_ScalpLabelLayout(fig, grid, axes, labels, connectors))


def open_scalp_chart(parent, trade: pd.Series, bars: pd.DataFrame, view_start, view_end,
                     tick_size: float, on_previous=None, on_next=None,
                     has_previous: bool = False, has_next: bool = False,
                     position_text: str = "", group: pd.DataFrame | None = None,
                     review_panel=None):
    bar_sec = float((bars["DateTime"].iloc[1] - bars["DateTime"].iloc[0]).total_seconds())
    bars = _add_bollinger_bands(
        _scalp_oscillators(bars.assign(FlowState=_flow_state(bars, bar_sec)), bar_sec)
    )
    v = bars[(bars["DateTime"] >= view_start) & (bars["DateTime"] < view_end)].reset_index(drop=True)
    if v.empty:
        messagebox.showerror("Chart error", "No tick data in the selected window.", parent=parent)
        return

    legs = group.copy() if group is not None and len(group) > 0 else pd.DataFrame([trade])
    legs["PL"] = pd.to_numeric(legs["PL"], errors="coerce").fillna(0.0)
    legs = legs.sort_values("ExitDT").reset_index(drop=True)

    root = trade["Root"]
    side = trade["Side"]
    long_trade = side == "LONG"

    entry_dt = pd.Timestamp(legs["EntryDT"].min())
    entry_px = float(legs["EntryPrice"].iloc[0])
    last_exit = pd.Timestamp(legs["ExitDT"].max())
    n_legs = len(legs)
    total_pl = float(legs["PL"].sum())

    # Group exits that happen in same second and same price
    legs["_sec"] = legs["ExitDT"].dt.floor("s")
    exits = (legs.groupby(["_sec", "ExitPrice"], sort=False)
             .agg(n=("PL", "size"), pl=("PL", "sum"), first=("ExitDT", "min"))
             .reset_index().sort_values("first").reset_index(drop=True))

    win = tk.Toplevel(parent)
    win.title(f"SCALP  |  {trade['Ativo']}  |  {entry_dt:%d/%m/%Y} {_ts_ms(entry_dt)}  |  "
              f"{side}  |  {n_legs} contract(s)  |  P/L R$ {total_pl:.2f}")
    win.geometry("1400x980")
    _add_nav_bar(win, on_previous, on_next, has_previous, has_next, position_text)

    fig = Figure(figsize=(14, 9.5), dpi=config.FIG_DPI)
    gs = fig.add_gridspec(4, 1, height_ratios=[0.8, 9.0, 1.0, 1.0], hspace=0.04)
    ax_labels = fig.add_subplot(gs[0])
    ax = fig.add_subplot(gs[1])
    axv = fig.add_subplot(gs[2], sharex=ax)
    axc = fig.add_subplot(gs[3], sharex=ax)

    n = len(v)
    x = np.arange(n) + 0.5

    def xpos(dt):
        return (pd.Timestamp(dt) - view_start).total_seconds() / bar_sec

    span = max(v["High"].max() - v["Low"].min(), tick_size)
    min_body = max(span * 0.002, tick_size * 0.15)
    w = 0.7
    ax.vlines(x, v["Low"], v["High"], color="black", linewidth=0.7, zorder=2)
    for i in range(n):
        o, c = v.at[i, "Open"], v.at[i, "Close"]
        ax.add_patch(Rectangle((x[i] - w / 2, min(o, c)), w, max(abs(c - o), min_body),
                               facecolor="white" if c >= o else "black",
                               edgecolor="black", linewidth=0.5, zorder=3))

    bb_line = _plot_bollinger_bands(ax, x, v)
    _plot_solange_bands(ax, x, v)
    vwap_line, = ax.plot(x, v["VWAP"], color="#d4a000", linewidth=1.8, label="Daily VWAP")

    if config.SHOW_ABSORPTION_BANDS:
        for s, e in _runs(v["BullS"].values):
            for a in (ax, axv):
                a.axvspan(s, e, color="#0891b2", alpha=0.13, zorder=0)
        for s, e in _runs(v["BearS"].values):
            for a in (ax, axv):
                a.axvspan(s, e, color="#c026d3", alpha=0.13, zorder=0)
        for s, e in _runs(v["BullL"].values):
            ax.axvspan(s, e, ymin=0.95, ymax=1.0, color="#0891b2", alpha=0.55, zorder=1)
        for s, e in _runs(v["BearL"].values):
            ax.axvspan(s, e, ymin=0.95, ymax=1.0, color="#c026d3", alpha=0.55, zorder=1)

    entry_color = "#15803d" if long_trade else "#b91c1c"
    ex = xpos(entry_dt)

    exit_xs = []
    for _, e in exits.iterrows():
        xx = xpos(e["first"])
        exit_xs.append(xx)
        pl = float(e["pl"])
        col = "#15803d" if pl > 0 else "#b91c1c" if pl < 0 else "#6b7280"
        px = float(e["ExitPrice"])

        ax.plot([ex, xx], [entry_px, px], color=col, linewidth=1.8, zorder=5)
        ax.scatter([xx], [px], s=75, marker="X", color="#111827", edgecolor="white", linewidth=0.6, zorder=6)

    ax.scatter([ex], [entry_px], s=130, marker="^" if long_trade else "v",
               color=entry_color, edgecolor="black", linewidth=0.7, zorder=7)
    entry_text = (
        f"ENTRY {_ts_ms(entry_dt)}  {_price_fmt(root, entry_px)}"
        + (f"   ({n_legs} contracts)" if n_legs > 1 else "")
        + f"\n{_entry_volatility_text(bars, entry_dt, bar_sec)}"
    )
    _add_scalp_trade_labels(
        fig, gs, (ax_labels, ax, axv, axc), exits, root, xpos,
        entry_text, entry_dt, entry_px, entry_color,
    )

    lo = min(float(v["Low"].min()), entry_px, float(exits["ExitPrice"].min()))
    hi = max(float(v["High"].max()), entry_px, float(exits["ExitPrice"].max()))
    if v["VWAP"].notna().any():
        lo = min(lo, float(v["VWAP"].min()))
        hi = max(hi, float(v["VWAP"].max()))
    pad = max(hi - lo, tick_size) * 0.08
    ax.set_ylim(lo - pad - (hi - lo) * 0.22, hi + pad)  # room below candles for volume
    ax.set_ylabel("Price")
    legend_handles = [vwap_line, bb_line]
    if config.SHOW_ABSORPTION_BANDS:
        legend_handles += [
            Patch(color="#0891b2", alpha=0.4, label="Selling absorbed (bullish)"),
            Patch(color="#c026d3", alpha=0.4, label="Buying absorbed (bearish)"),
        ]
    ax.legend(handles=legend_handles, loc="upper left", fontsize=8, framealpha=0.9)

    # Per-bar traded quantity along the bottom ~18% of the price panel.
    axq = ax.twinx()
    axq.bar(x, v["Qty"], width=0.85, color="#6b7280", alpha=0.45, zorder=0)
    axq.set_ylim(0, max(float(v["Qty"].max()), 1.0) / 0.18)
    axq.axis("off")

    _plot_aggr_vol(axv, x, v["BuyVol"], v["SellVol"])

    axc.plot(x, v["CumDelta"], color="#2563eb", linewidth=1.4)
    axc.set_ylabel("Cum delta", fontsize=8)

    for a in (ax, axv, axc):
        a.axvline(ex, color=entry_color, linewidth=1.0, linestyle=":")
        for xx in exit_xs:
            a.axvline(xx, color="#111827", linewidth=0.7, linestyle=":")
        a.set_axisbelow(True)
        a.grid(True, axis="y", alpha=0.18)
        a.grid(True, axis="x", alpha=0.11)
        a.margins(x=0.005)
        a.tick_params(axis="y", labelsize=8)

    for a in (ax, axv):
        a.tick_params(labelbottom=False)

    _set_scalp_time_labels(axc, v)

    result_word = "WIN" if total_pl > 0 else "LOSS" if total_pl < 0 else "FLAT"
    hold_sec = (last_exit - entry_dt).total_seconds()
    fig.suptitle(
        f"{trade['Ativo']}  {entry_dt:%d/%m/%Y}   {side}   Qty {n_legs}   "
        f"P/L R$ {total_pl:.2f} ({result_word})   Entry {_ts_ms(entry_dt)}  "
        f"Last exit {_ts_ms(last_exit)}  Hold {hold_sec:.0f}s",
        x=0.07, ha="left", fontsize=12, fontweight="bold", y=0.985
    )

    flow_trade = trade.copy()
    flow_trade["EntryDT"] = entry_dt
    lines = _flow_summary_lines(bars, flow_trade, bar_sec)
    if lines:
        fig.text(0.07, 0.02, "\n".join(lines), va="bottom", ha="left", fontsize=9.5)

    fig.subplots_adjust(left=0.07, right=0.985, top=0.955, bottom=0.20 if lines else 0.14)
    chart_area = _chart_area(win, review_panel)
    canvas = FigureCanvasTkAgg(fig, master=chart_area)
    canvas.draw()
    canvas.get_tk_widget().pack(fill=tk.BOTH, expand=True)
    NavigationToolbar2Tk(canvas, chart_area).update()
    win.focus_set()
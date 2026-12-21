"""Load trade exports and market data, normalize fields, calculate indicators, and calculate trade P/L."""

from __future__ import annotations

import hashlib
import warnings
from collections import defaultdict, deque
from pathlib import Path

import numpy as np
import pandas as pd


MARKET_ROOT_BY_CHOICE = {
    "WINFUT": "WIN",
    "WDOFUT": "WDO",
    "BOVESPA": "BOVESPA",
}

# R$ per 1.0 price point, per contract
POINT_VALUE = {"WIN": 0.2, "WDO": 10.0, "BOVESPA": 1.0}

# Positional names for first columns of the all_operations export
ALL_OPS_COLUMNS = [
    "Corretora", "Conta", "Titular", "ClOrdID", "Ativo", "Lado", "Status",
    "Criacao", "UltimaAtualizacao", "Preco", "PrecoStop", "Qtd", "PrecoMedio", "QtdExecutada"
]

TRADE_SOURCES = {"REPLAY": "Replay", "NELO": "Simulator", "NLGC": "Real"}


def _trade_source(order_id: str) -> str:
    prefix, separator, _ = order_id.partition(".")
    return TRADE_SOURCES.get(prefix.upper(), "Unknown") if separator else "Unknown"


def _read_csv_flexible(path: Path, **kwargs) -> pd.DataFrame:
    last_error = None
    for encoding in ("cp1252", "latin1", "utf-8-sig", "utf-8"):
        try:
            return pd.read_csv(path, encoding=encoding, **kwargs)
        except UnicodeDecodeError as exc:
            last_error = exc
    raise last_error


def br_number(value):
    """Parse Brazilian-formatted numbers."""
    if value is None or (isinstance(value, float) and np.isnan(value)):
        return np.nan
    text = str(value).strip()
    if text in {"", "-", " - ", "nan", "None"}:
        return np.nan
    text = text.replace(" ", "").replace(".", "").replace(",", ".")
    try:
        return float(text)
    except ValueError:
        return np.nan


def _parse_dt(value):
    """Keep milliseconds if present."""
    text = str(value).strip()
    if not text or text.lower() == "nan":
        return pd.NaT
    for fmt in ("%d/%m/%Y %H:%M:%S.%f", "%d/%m/%Y %H:%M:%S"):
        try:
            return pd.to_datetime(text, format=fmt)
        except (ValueError, TypeError):
            continue
    return pd.to_datetime(text, dayfirst=True, errors="coerce")


def _find_header_line(path: Path, starts_with: str) -> int | None:
    for encoding in ("cp1252", "latin1", "utf-8-sig", "utf-8"):
        try:
            with open(path, "r", encoding=encoding) as handle:
                for i, line in enumerate(handle):
                    if line.startswith(starts_with):
                        return i
            return None
        except UnicodeDecodeError:
            continue
    return None


def find_trade_header(path: Path) -> int:
    """Basic Profit export header."""
    for encoding in ("cp1252", "latin1", "utf-8-sig", "utf-8"):
        try:
            with open(path, "r", encoding=encoding) as handle:
                for i, line in enumerate(handle):
                    if line.startswith("Ativo;") and "Abertura" in line and "Fechamento" in line:
                        return i
            break
        except UnicodeDecodeError:
            continue
    raise ValueError(f"Could not find the basic trade table header in {path}")


def detect_trade_format(path: Path) -> str:
    if _find_header_line(path, "Corretora;") is not None:
        return "all_operations"
    if _find_header_line(path, "Ativo;") is not None:
        return "basic"
    raise ValueError(
        f"Unsupported trades file: {path.name}. "
        f"Expected 'Ativo;' (basic) or 'Corretora;' (all operations)."
    )


def _root_from_ativo(ativo: str) -> str:
    a = str(ativo).strip().upper()
    if a.startswith("WIN"):
        return "WIN"
    if a.startswith("WDO"):
        return "WDO"
    return "BOVESPA"


def format_duration(seconds) -> str:
    if pd.isna(seconds):
        return ""
    s = int(round(float(seconds)))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    if h:
        return f"{h}h {m:02d}m {sec:02d}s"
    if m:
        return f"{m}m {sec:02d}s"
    return f"{sec}s"


def format_gap(seconds) -> str:
    if pd.isna(seconds):
        return "—"
    if seconds < 0:
        return "overlap"
    return format_duration(seconds)


def trade_entry_groups(df: pd.DataFrame):
    """Group exit legs by entry, keeping unidentifiable rows independent."""
    sources = df["Source"] if "Source" in df else [""] * len(df)
    positions = df["PositionId"] if "PositionId" in df else [None] * len(df)
    keys = [
        ("row", i) if pd.isna(position) else ("entry", source, position)
        for i, (source, position) in enumerate(zip(sources, positions))
    ]
    codes, _ = pd.factorize(pd.Series(keys, dtype=object), sort=False)
    return df.groupby(codes, sort=False)


def aggregate_trade_entries(df: pd.DataFrame) -> pd.DataFrame:
    """Combine closed legs into entry-level results without changing the input."""
    rows = []
    for _, group in trade_entry_groups(df):
        row = group.iloc[0].copy()
        row["PL"] = group["PL"].sum(min_count=1)
        row["ExitDT"] = group["ExitDT"].max()
        row["DurationSec"] = max((row["ExitDT"] - row["EntryDT"]).total_seconds(), 0.0)
        rows.append(row)
    return pd.DataFrame(rows).reset_index(drop=True) if rows else df.copy()


def _finalize_trades_df(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()

    if "Source" not in df.columns:
        df["Source"] = "Basic export"
    if "PositionId" not in df.columns:
        df["PositionId"] = pd.NA
    if "PositionQty" not in df.columns:
        df["PositionQty"] = df["Qty"]

    df["_pos_key"] = df["PositionId"].where(
        df["PositionId"].notna(),
        pd.Series(range(len(df)), index=df.index).astype(str)
    )
    df = df.sort_values(["EntryDT", "_pos_key", "ExitDT"]).reset_index(drop=True)
    df["LegNo"] = df.groupby("_pos_key").cumcount() + 1
    df["GroupNo"] = df.groupby("_pos_key", sort=False).ngroup()

    raw_seconds = (df["ExitDT"] - df["EntryDT"]).dt.total_seconds().clip(lower=0)
    df["DurationSec"] = raw_seconds
    df["Duration"] = raw_seconds.map(format_duration)
    df["Date"] = df["EntryDT"].dt.date
    df["Time"] = df["EntryDT"].dt.strftime("%H:%M:%S")
    df["Outcome"] = np.select([df["PL"] > 0, df["PL"] < 0], ["Win", "Loss"], default="Flat")

    def make_id(row):
        key = "|".join([
            str(row["Ativo"]),
            row["EntryDT"].isoformat(),
            row["ExitDT"].isoformat(),
            str(row["Lado"]),
            f"{float(row['EntryPrice']):.6f}",
            f"{float(row['ExitPrice']):.6f}",
            str(row["_pos_key"]),
            str(row["LegNo"]),
        ])
        return hashlib.sha1(key.encode("utf-8")).hexdigest()[:14]

    df["trade_id"] = df.apply(make_id, axis=1)
    df["PositionId"] = df["_pos_key"]
    df = df.drop(columns=["_pos_key"])

    return _add_daily_fields(df)


def _add_daily_fields(df: pd.DataFrame) -> pd.DataFrame:
    df = df.drop(columns=["TradeNoDay", "TradesDay", "DayPLBefore", "DayPLAfter",
                          "GapPrevSec", "GapPrev"], errors="ignore").copy()
    days = df.groupby(["Source", "Date"])
    df["DayPLBefore"] = days["PL"].cumsum() - df["PL"]
    df["DayPLAfter"] = days["PL"].cumsum()
    keys = ["Source", "Date", "PositionId"]
    df["_LastExit"] = df.groupby(keys, sort=False)["ExitDT"].transform("max")
    entries = df.drop_duplicates(keys)[keys + ["EntryDT", "_LastExit"]].copy()
    entry_days = entries.groupby(["Source", "Date"], sort=False)
    entries["TradeNoDay"] = entry_days.cumcount() + 1
    entries["TradesDay"] = entry_days["PositionId"].transform("count")
    entries["GapPrevSec"] = (entries["EntryDT"] - entry_days["_LastExit"].shift(1)).dt.total_seconds()
    df = df.merge(entries[keys + ["TradeNoDay", "TradesDay", "GapPrevSec"]], on=keys, how="left", sort=False)
    df = df.drop(columns="_LastExit")
    df["GapPrev"] = df["GapPrevSec"].map(format_gap)

    return df


def _load_trades_basic(path: Path) -> pd.DataFrame:
    header_row = find_trade_header(path)
    df = _read_csv_flexible(path, sep=";", skiprows=header_row, dtype=str)
    df.columns = [c.strip() for c in df.columns]

    required = ["Ativo", "Abertura", "Fechamento", "Lado", "Preço Compra", "Preço Venda"]
    missing = [c for c in required if c not in df.columns]
    if missing:
        raise ValueError(f"Trade file is missing columns: {missing}")

    df = df[df["Ativo"].notna()].copy()
    df["EntryDT"] = df["Abertura"].map(_parse_dt)
    df["ExitDT"] = df["Fechamento"].map(_parse_dt)
    df = df[df["EntryDT"].notna() & df["ExitDT"].notna()].copy()

    df["Root"] = df["Ativo"].map(_root_from_ativo)

    for col in ["Preço Compra", "Preço Venda", "Res. Operação", "Qtd Compra", "Qtd Venda", "Total"]:
        if col in df.columns:
            df[col + "_num"] = df[col].map(br_number)

    df["Side"] = df["Lado"].map({"C": "LONG", "V": "SHORT"}).fillna(df["Lado"])
    df["BuyPrice"] = df["Preço Compra_num"]
    df["SellPrice"] = df["Preço Venda_num"]
    df["EntryPrice"] = np.where(df["Lado"].eq("C"), df["BuyPrice"], df["SellPrice"])
    df["ExitPrice"] = np.where(df["Lado"].eq("C"), df["SellPrice"], df["BuyPrice"])
    df["PL"] = df.get("Res. Operação_num", np.nan)
    df["Qty"] = df[[c for c in ["Qtd Compra_num", "Qtd Venda_num"] if c in df.columns]].max(axis=1)
    df["PositionId"] = pd.NA
    df["PositionQty"] = df["Qty"]
    return _finalize_trades_df(df)


def _pl_points(root: str, side: str, entry: float, exit_: float) -> float:
    pts = (exit_ - entry) if side == "LONG" else (entry - exit_)
    return float(pts * POINT_VALUE.get(root, 1.0))


def _qty(value, default=1) -> int:
    n = br_number(value)
    return default if pd.isna(n) else max(1, int(round(float(n))))


def _load_trades_all_operations(path: Path) -> pd.DataFrame:
    header_row = _find_header_line(path, "Corretora;")
    raw = _read_csv_flexible(path, sep=";", skiprows=header_row, dtype=str, header=0)
    if raw.shape[1] < len(ALL_OPS_COLUMNS):
        raise ValueError("All-operations file has fewer columns than expected.")

    names = list(raw.columns)
    names[:len(ALL_OPS_COLUMNS)] = ALL_OPS_COLUMNS
    raw.columns = names
    raw = raw.fillna("")

    for c in ("ClOrdID", "Ativo", "Lado", "Status"):
        raw[c] = raw[c].astype(str).str.strip()

    # 1) Build orders (parent Executada + child Trade fills)
    orders = []
    replay_missing_fills = 0
    unknown_orders = 0
    i, n = 0, len(raw)
    while i < n:
        row = raw.iloc[i]
        status = row["Status"]
        if "xecut" in status and row["Ativo"]:
            ativo = row["Ativo"]
            lado = row["Lado"].upper()
            source = _trade_source(row["ClOrdID"])
            if source == "Unknown":
                unknown_orders += 1
            parent_dt = _parse_dt(row["UltimaAtualizacao"])
            if pd.isna(parent_dt):
                parent_dt = _parse_dt(row["Criacao"])
            parent_px = br_number(row["PrecoMedio"])
            parent_q = _qty(row["QtdExecutada"], default=_qty(row["Qtd"]))

            fills = []
            invalid_replay_fill = False
            j = i + 1
            while j < n and raw.iloc[j]["Status"] == "Trade":
                tr = raw.iloc[j]
                tdt = _parse_dt(tr["Criacao"])
                if pd.isna(tdt):
                    if source == "Replay":
                        invalid_replay_fill = True
                    else:
                        tdt = parent_dt
                tpx = br_number(tr["PrecoMedio"])
                if pd.isna(tpx):
                    tpx = parent_px
                if source == "Replay" and pd.isna(tpx):
                    invalid_replay_fill = True
                tq = _qty(tr["QtdExecutada"], default=1)
                if pd.notna(tdt) and pd.notna(tpx):
                    fills.extend([(tdt, float(tpx))] * tq)
                j += 1

            if source == "Replay" and (not fills or invalid_replay_fill):
                replay_missing_fills += 1
            elif not fills and pd.notna(parent_dt) and pd.notna(parent_px):
                fills = [(parent_dt, float(parent_px))] * parent_q

            if fills and lado in ("C", "V"):
                fills.sort(key=lambda f: f[0])
                orders.append({
                    "id": row["ClOrdID"] or f"row_{i}",
                    "ativo": ativo,
                    "root": _root_from_ativo(ativo),
                    "lado": lado,
                    "source": source,
                    "fills": fills,
                    "first_dt": fills[0][0],
                })
            i = j
        else:
            i += 1

    import_warnings = []
    if replay_missing_fills:
        import_warnings.append(
            f"Replay history excluded: {replay_missing_fills} executed order(s) have no usable "
            "Trade fill time or price. Export the orders with their Trade rows to review the replay."
        )
        orders = [order for order in orders if order["source"] != "Replay"]
    if unknown_orders:
        import_warnings.append(
            f"{unknown_orders} executed order(s) have an unknown ClOrdID prefix and were excluded: "
            "their source cannot be identified safely."
        )
        orders = [order for order in orders if order["source"] != "Unknown"]
    if not orders:
        raise ValueError("\n\n".join(import_warnings) or "No executed orders found in the all-operations file.")
    if any(order["source"] == "Replay" for order in orders):
        import_warnings.append(
            "Replay order IDs do not identify separate replay sessions. "
            "Use an export containing only one replay run per instrument; mixed runs cannot be matched reliably."
        )
    for message in import_warnings:
        warnings.warn(message, UserWarning)
    orders.sort(key=lambda o: (o["first_dt"], o["id"]))

    # 2) FIFO matching per source and exact contract
    long_lots = defaultdict(deque)     # opened by C, closed by V
    short_lots = defaultdict(deque)    # opened by V, closed by C
    rows = []

    for o in orders:
        ativo, root = o["ativo"], o["root"]
        key = (o["source"], ativo)
        if o["lado"] == "C":
            closing, opening = short_lots[key], long_lots[key]
            closed_side, closed_lado = "SHORT", "V"
        else:
            closing, opening = long_lots[key], short_lots[key]
            closed_side, closed_lado = "LONG", "C"

        opening_fills = []
        for fdt, fpx in o["fills"]:
            if closing:
                lot = closing[0]
                rows.append({
                    "Ativo": ativo,
                    "Source": o["source"],
                    "Root": root,
                    "Lado": closed_lado,
                    "Side": closed_side,
                    "EntryDT": lot["dt"],
                    "ExitDT": fdt,
                    "EntryPrice": lot["price"],
                    "ExitPrice": fpx,
                    "Qty": 1.0,
                    "PL": _pl_points(root, closed_side, lot["price"], fpx),
                    "PositionId": lot["id"],
                    "PositionQty": lot["qty"],
                })
                lot["remaining"] -= 1
                if lot["remaining"] == 0:
                    closing.popleft()
            else:
                opening_fills.append((fdt, fpx))

        if opening_fills:
            opening.append({
                "id": o["id"],
                "dt": opening_fills[0][0],                              # one entry time per order (first fill)
                "price": float(np.mean([p for _, p in opening_fills])), # avg entry price
                "qty": len(opening_fills),
                "remaining": len(opening_fills),
            })

    if not rows:
        raise ValueError("\n\n".join(import_warnings + ["No closed trades matched in all-operations file."]))
    return _finalize_trades_df(pd.DataFrame(rows))


def load_trades(path: Path) -> pd.DataFrame:
    fmt = detect_trade_format(path)
    if fmt == "all_operations":
        return _load_trades_all_operations(path)
    return _load_trades_basic(path)


def load_market(path: Path, fast_ma: int = 9, slow_ma: int = 20) -> pd.DataFrame:
    df = _read_csv_flexible(path, sep=";", dtype=str)
    headers = [str(column).strip().lower().lstrip("\ufeff") for column in df.columns]
    if len(headers) >= 9 and headers[:3] == ["ativo", "data", "hora"]:
        df = df.iloc[:, :9].copy()
        df.columns = ["Asset", "DateText", "TimeText", "Open", "High", "Low", "Close", "Volume", "Quantity"]
        timestamps = df["DateText"] + " " + df["TimeText"]
    elif len(headers) >= 8 and headers[:3] == ["ativo", "data", "abertura"]:
        df = df.iloc[:, :8].copy()
        df.columns = ["Asset", "DateText", "Open", "High", "Low", "Close", "Volume", "Quantity"]
        df["TimeText"] = ""
        timestamps = df["DateText"]
    else:
        raise ValueError(f"Market file {path.name} does not look like a Profit daily or intraday OHLC export.")

    df["DateTime"] = pd.to_datetime(timestamps, format="mixed", dayfirst=True, errors="coerce")
    df = df[df["DateTime"].notna()].copy()

    for col in ["Open", "High", "Low", "Close", "Volume", "Quantity"]:
        df[col] = df[col].map(br_number)

    return add_market_indicators(df, fast_ma, slow_ma)


def load_15min_markets(files: dict[str, Path], fast_ma: int = 9, slow_ma: int = 20):
    markets = {}
    for key, path in files.items():
        if key not in ("DOLLAR", "WIN"):
            raise ValueError(f"Unknown 15-minute market: {key}")
        market = load_market(path, fast_ma, slow_ma)
        if market.empty:
            raise ValueError(f"No valid market bars found in {path.name}.")
        assets = market["Asset"].astype(str).str.strip().str.upper()
        prefixes = ("DOLPRO", "DOLFUT", "WDOFUT") if key == "DOLLAR" else ("WINFUT", "INDFUT")
        if not assets.str.startswith(prefixes).all():
            raise ValueError(f"{path.name} must start with {', '.join(prefixes)} in the Ativo column.")
        markets[key] = market
    return markets


def add_market_indicators(df: pd.DataFrame, fast_ma: int = 9, slow_ma: int = 20) -> pd.DataFrame:
    df = df.dropna(subset=["Open", "High", "Low", "Close"]).sort_values("DateTime").reset_index(drop=True)
    df["SessionDate"] = df["DateTime"].dt.date

    df["MA9"] = df["Close"].rolling(fast_ma, min_periods=1).mean()
    df["MA20"] = df["Close"].rolling(slow_ma, min_periods=1).mean()

    df["DayHighKnown"] = df.groupby("SessionDate")["High"].cummax()
    df["DayLowKnown"] = df.groupby("SessionDate")["Low"].cummin()

    daily = df.groupby("SessionDate").agg(SessionHigh=("High", "max"), SessionLow=("Low", "min")).reset_index()
    daily["PrevHigh"] = daily["SessionHigh"].shift(1)
    daily["PrevLow"] = daily["SessionLow"].shift(1)

    return df.merge(daily[["SessionDate", "PrevHigh", "PrevLow"]], on="SessionDate", how="left")


def load_all(
    trades_file: Path,
    market_choice: str,
    market_file: Path | None = None,
    fast_ma=9,
    slow_ma=20,
    market_df: pd.DataFrame | None = None,
):
    if market_choice not in MARKET_ROOT_BY_CHOICE:
        raise ValueError(f"Unknown market choice: {market_choice}")

    selected_root = MARKET_ROOT_BY_CHOICE[market_choice]
    trades = load_trades(trades_file)
    trades = trades[trades["Root"] == selected_root].copy().reset_index(drop=True)

    if trades.empty:
        raise ValueError(
            f"No {market_choice} trades found in {trades_file.name}. "
            f"Check selected market type and trade file."
        )

    if market_df is None:
        if market_file is None:
            raise ValueError("No market data was provided.")
        market_df = load_market(market_file, fast_ma, slow_ma)

    if selected_root == "BOVESPA" and "Asset" in market_df.columns:
        unique_assets = (
            market_df["Asset"].astype(str).str.strip().str.upper()
            .replace({"": np.nan, "NAN": np.nan}).dropna().unique().tolist()
        )
        if len(unique_assets) == 1:
            asset = unique_assets[0]
            trades = trades[trades["Ativo"].astype(str).str.upper() == asset].copy().reset_index(drop=True)
            if trades.empty:
                raise ValueError(
                    f"Data file appears to be for {asset}, but no matching trades were found in {trades_file.name}."
                )

    return _add_daily_fields(trades), {selected_root: market_df}
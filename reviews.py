"""Persist process-review grades, setup labels, mistake tags, notes, and timestamps for individual trades."""

from __future__ import annotations

from pathlib import Path
from datetime import datetime
import hashlib
import json
import pandas as pd

REVIEW_COLUMNS = ["trade_id", "process_grade", "setup", "mistake_tag", "notes", "updated_at"]


def load_reviews(path: Path) -> pd.DataFrame:
    if not path.exists():
        return pd.DataFrame(columns=REVIEW_COLUMNS)
    df = pd.read_csv(path, dtype=str).fillna("")
    for col in REVIEW_COLUMNS:
        if col not in df.columns:
            df[col] = ""
    return df[REVIEW_COLUMNS].drop_duplicates("trade_id", keep="last")


def save_review(path: Path, trade_id: str, process_grade: str, setup: str, mistake_tag: str, notes: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    df = load_reviews(path)
    row = {
        "trade_id": trade_id,
        "process_grade": process_grade,
        "setup": setup.strip(),
        "mistake_tag": mistake_tag,
        "notes": notes.strip().replace("\r\n", "\n"),
        "updated_at": datetime.now().isoformat(timespec="seconds"),
    }
    df = df[df["trade_id"] != trade_id]
    df = pd.concat([df, pd.DataFrame([row])], ignore_index=True)
    df.to_csv(path, index=False, encoding="utf-8-sig")


def merge_reviews(trades: pd.DataFrame, reviews: pd.DataFrame) -> pd.DataFrame:
    result = trades.copy()
    for col in REVIEW_COLUMNS[1:]:
        result[col] = ""
    if reviews.empty:
        result["process_grade"] = "Unreviewed"
        return result

    if "PositionId" in trades.columns and "Source" in trades.columns:
        groups = trades.groupby(["Source", "PositionId"], sort=False, dropna=False)
        grouped_indices = [group.index for _, group in groups]
    else:
        grouped_indices = [[index] for index in trades.index]

    for indices in grouped_indices:
        group = trades.loc[indices]
        # Missing position IDs are independent trades, not one shared position.
        if "PositionId" in group and group["PositionId"].isna().any():
            for index in indices:
                _apply_group_review(result, trades.loc[[index]], reviews)
        else:
            _apply_group_review(result, group, reviews)
    result.loc[result["process_grade"].eq(""), "process_grade"] = "Unreviewed"
    return result


def review_id(trade: pd.Series) -> str:
    position = trade.get("PositionId")
    source = trade.get("Source")
    if pd.isna(position) or pd.isna(source):
        return str(trade["trade_id"])
    key = json.dumps([str(source), str(position)], ensure_ascii=False)
    return "position:" + hashlib.sha256(key.encode("utf-8")).hexdigest()


def _apply_group_review(result: pd.DataFrame, group: pd.DataFrame, reviews: pd.DataFrame):
    shared = reviews[reviews["trade_id"] == review_id(group.iloc[0])]
    if not shared.empty:
        chosen = shared.iloc[-1]
        notes = chosen["notes"]
    else:
        old = reviews[reviews["trade_id"].isin(group["trade_id"])].sort_values("updated_at", kind="stable")
        if old.empty:
            return
        chosen = old.iloc[-1]
        notes = "\n\n".join(dict.fromkeys(note.strip() for note in old["notes"] if note.strip()))
    for col in REVIEW_COLUMNS[1:]:
        result.loc[group.index, col] = notes if col == "notes" else chosen[col]

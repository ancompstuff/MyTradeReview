import csv
import tempfile
import unittest
import warnings
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
from matplotlib import pyplot as plt
from matplotlib.backends.backend_agg import FigureCanvasAgg

from charting import create_day_figure
from data_loader import ALL_OPS_COLUMNS, _finalize_trades_df, add_market_indicators, aggregate_trade_entries, load_trades
from reviews import merge_reviews
from stats import make_stats_report
from test_trade_sources import order


def make_legs():
    rows = []
    start = pd.Timestamp("2026-12-17 09:00")
    for entry in range(34):
        for leg in range(4 if entry < 23 else 3):
            entry_time = start + pd.Timedelta(minutes=entry * 3)
            rows.append({
                "Ativo": "WINFUT", "Root": "WIN", "Source": "Replay",
                "Lado": "C", "Side": "LONG", "EntryDT": entry_time,
                "ExitDT": entry_time + pd.Timedelta(seconds=30 + 30 * leg),
                "EntryPrice": 100.0, "ExitPrice": 110.0 if entry == 0 else 90.0,
                "Qty": 1.0, "PositionQty": 4 if entry < 23 else 3,
                "PositionId": f"REPLAY.{entry}",
                "PL": (10.0 if leg == 0 else -2.0) if entry == 0 else -1.0,
            })
    return _finalize_trades_df(pd.DataFrame(rows))


class EntryStatisticsTests(unittest.TestCase):
    def test_summary_and_numbering_use_entries_not_contract_legs(self):
        legs = make_legs()
        self.assertEqual(len(legs), 125)
        self.assertEqual(legs.TradeNoDay.iloc[:5].tolist(), [1, 1, 1, 1, 2])
        self.assertTrue(legs.TradesDay.eq(34).all())
        self.assertEqual(legs.GapPrevSec.iloc[4], 60)
        trades = merge_reviews(legs, pd.DataFrame())
        report = make_stats_report(trades)
        self.assertIn("  34 trades | Net R$   -117.00 | Win  2.9% | Avg R$   -3.44 | PF 0.03", report)
        self.assertIn("Average trades/day: 34.0 | Max trades in a day: 34", report)
        self.assertIn("Trades 1-3      3 trades", report)
        entries = aggregate_trade_entries(trades)
        self.assertEqual(entries.DurationSec.iloc[0], 120)
        self.assertEqual(entries.PL.iloc[0], 4)

    def test_unidentified_and_different_source_entries_remain_separate(self):
        legs = make_legs().iloc[:4].copy()
        legs["PositionId"] = [None, None, "same", "same"]
        legs["Source"] = ["Replay", "Replay", "Replay", "Simulator"]
        self.assertEqual(len(aggregate_trade_entries(legs)), 4)

    def test_import_multi_contract_order_with_partial_exits(self):
        day = "17/12/2026 "
        opening = order("REPLAY.1", "C", day + "09:00:00", day + "09:00:00", "100", day + "09:00:00")
        opening[0][11] = opening[0][13] = opening[1][13] = "4"
        first_exit = order("REPLAY.2", "V", day + "09:01:00", day + "09:01:00", "110", day + "09:01:00")
        second_exit = order("REPLAY.3", "V", day + "09:02:00", day + "09:02:00", "90", day + "09:02:00")
        for exit_order in (first_exit, second_exit):
            exit_order[0][11] = exit_order[0][13] = exit_order[1][13] = "2"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "operations.csv"
            with path.open("w", newline="", encoding="utf-8") as handle:
                writer = csv.writer(handle, delimiter=";")
                writer.writerow(ALL_OPS_COLUMNS)
                for rows in (opening, first_exit, second_exit):
                    writer.writerows(rows)
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                legs = load_trades(path)
        self.assertEqual(len(legs), 4)
        self.assertEqual(legs.TradeNoDay.tolist(), [1, 1, 1, 1])
        entry = aggregate_trade_entries(legs).iloc[0]
        self.assertEqual(entry.PL, 0)
        self.assertEqual(entry.DurationSec, 120)

    def test_outcome_filter_retains_every_leg_of_matching_entry(self):
        from app import TradeReviewApp

        legs = merge_reviews(make_legs().iloc[:7], pd.DataFrame())
        value = lambda text: SimpleNamespace(get=lambda: text)
        window = SimpleNamespace(
            trades=legs, _source_trades=lambda: legs.copy(), instrument_var=value("All"),
            outcome_var=value("Win"), review_filter_var=value("All"), populate_tree=lambda: None,
        )
        TradeReviewApp.apply_filters(window)
        self.assertEqual(len(window.view_df), 4)
        self.assertEqual(window.view_df.PL.sum(), 4)

    def test_day_chart_counts_entries_and_keeps_realized_exit_timing(self):
        legs = make_legs().iloc[:7]
        market = pd.DataFrame({
            "DateTime": pd.date_range("2026-12-17 09:00", periods=8, freq="min"),
            "Open": 100.0, "High": 115.0, "Low": 85.0, "Close": 100.0,
            "Quantity": 10.0,
        })
        market = add_market_indicators(market)
        fig = create_day_figure(market, legs, legs.Date.iloc[0])
        self.addCleanup(plt.close, fig)
        FigureCanvasAgg(fig).draw()
        self.assertIn("2 trades", fig._suptitle.get_text())
        labels = [text.get_text() for text in fig.axes[0].texts if text.get_text().startswith("#")]
        self.assertEqual(len(labels), 2)
        pnl = fig.axes[3].lines[0]
        self.assertEqual(len(pnl.get_xdata()), 9)
        self.assertEqual(pnl.get_ydata()[-1], legs.PL.sum())


if __name__ == "__main__":
    unittest.main()

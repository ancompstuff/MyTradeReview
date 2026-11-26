import csv
import os
import tempfile
import unittest
import warnings
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from data_loader import ALL_OPS_COLUMNS, load_trades
from reviews import load_reviews, merge_reviews, save_review


def order(order_id, side, created, updated, price, fill_time=None):
    parent = ["broker", "account", "holder", order_id, "WINFUT", side, "Executada",
              created, updated, price, "", "1", price, "1"]
    if fill_time is None:
        return [parent]
    return [parent, ["", "", "", "", "", "", "Trade", fill_time, "", "", "", "", price, "1"]]


class TradeSourceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "trades.csv"

    def load(self, orders):
        with self.path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle, delimiter=";")
            writer.writerow(ALL_OPS_COLUMNS)
            for rows in orders:
                writer.writerows(rows)
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            trades = load_trades(self.path)
        return trades, [str(w.message) for w in caught]

    def test_mixed_sources_match_and_accumulate_independently(self):
        day = "05/11/2026 "
        update = "23/11/2026 12:00:00"
        replay = [
            order("REPLAY.1", "C", day + "08:59:00", update, "100", day + "09:00:00"),
            order("REPLAY.2", "V", day + "08:59:00", update, "110", day + "09:02:00"),
        ]
        simulator = [
            order("NELO.1", "V", day + "08:59:00", update, "200", day + "09:01:00"),
            order("NELO.2", "C", day + "08:59:00", update, "190", day + "09:03:00"),
        ]
        trades, messages = self.load([replay[0], simulator[0], replay[1], simulator[1]])
        self.assertEqual(len(trades), 2)
        self.assertTrue(any("separate replay sessions" in m for m in messages))
        by_source = trades.set_index("Source")
        self.assertEqual(by_source.loc["Replay", "Side"], "LONG")
        self.assertEqual(by_source.loc["Simulator", "Side"], "SHORT")
        self.assertEqual(by_source.loc["Replay", "EntryDT"], pd.Timestamp("2026-11-05 09:00:00"))
        self.assertEqual(by_source.loc["Replay", "ExitDT"], pd.Timestamp("2026-11-05 09:02:00"))
        self.assertEqual(by_source.loc["Simulator", "EntryDT"], pd.Timestamp("2026-11-05 09:01:00"))
        self.assertEqual(by_source.loc["Simulator", "ExitDT"], pd.Timestamp("2026-11-05 09:03:00"))
        self.assertEqual(by_source["TradeNoDay"].to_dict(), {"Replay": 1, "Simulator": 1})
        self.assertEqual(by_source["DayPLAfter"].to_dict(), {"Replay": 2.0, "Simulator": 2.0})

        replay_only, _ = self.load(replay)
        self.assertEqual(replay_only.iloc[0].trade_id, by_source.loc["Replay", "trade_id"])
        review_path = Path(self.temp.name) / "reviews.csv"
        save_review(review_path, replay_only.iloc[0].trade_id, "Good", "", "", "note")
        merged = merge_reviews(trades, load_reviews(review_path)).set_index("Source")
        self.assertEqual(merged.loc["Replay", "notes"], "note")
        self.assertEqual(merged.loc["Simulator", "notes"], "")

    def test_replay_without_fill_times_excludes_entire_replay_only(self):
        day = "05/11/2026 "
        update = "23/11/2026 12:00:00"
        incomplete = [
            order("REPLAY.1", "C", day + "09:00:00", update, "100"),
            order("REPLAY.2", "V", day + "09:01:00", update, "110", day + "09:02:00"),
        ]
        simulator = [
            order("NELO.1", "C", day + "09:00:00", day + "09:00:01", "100"),
            order("NELO.2", "V", day + "09:01:00", day + "09:01:01", "110"),
        ]
        trades, messages = self.load(incomplete + simulator)
        self.assertEqual(trades.Source.tolist(), ["Simulator"])
        self.assertTrue(any("Replay history excluded" in m for m in messages))
        with self.assertRaisesRegex(ValueError, "Replay history excluded"):
            self.load(incomplete)

    def test_unknown_prefix_excluded_and_real_orders_accepted(self):
        day = "25/11/2026 "
        real = [
            order("NLGC.1", "C", day + "09:00:00", day + "09:00:01", "100", day + "09:00:02"),
            order("NLGC.2", "V", day + "09:01:00", day + "09:01:01", "110", day + "09:01:02"),
        ]
        unknown = [
            order("EXTERNAL.1", "C", day + "09:00:00", day + "09:00:01", "100", day + "09:00:02"),
            order("EXTERNAL.2", "V", day + "09:01:00", day + "09:01:01", "110", day + "09:01:02"),
        ]
        trades, messages = self.load(real + unknown)
        self.assertEqual(trades.Source.tolist(), ["Real"])
        self.assertTrue(any("unknown ClOrdID prefix" in m for m in messages))
        with self.assertRaisesRegex(ValueError, "unknown ClOrdID prefix"):
            self.load(unknown)

    def test_replay_invalid_child_time_excludes_source(self):
        day = "05/11/2026 "
        update = "23/11/2026 12:00:00"
        replay = [
            order("REPLAY.1", "C", day + "09:00:00", update, "100", "not a time"),
            order("REPLAY.2", "V", day + "09:01:00", update, "110", day + "09:02:00"),
        ]
        with self.assertRaisesRegex(ValueError, "Replay history excluded"):
            self.load(replay)

    @unittest.skipUnless(os.environ.get("DISPLAY"), "GUI test requires a display")
    def test_source_selector_scopes_reviews_statistics_charts_and_pdf(self):
        import app

        day = "05/11/2026 "
        rows = [
            order("REPLAY.1", "C", day + "08:59:00", day + "12:00:00", "100", day + "09:00:00"),
            order("NELO.1", "C", day + "08:59:00", day + "12:00:00", "100", day + "09:01:00"),
            order("REPLAY.2", "V", day + "08:59:00", day + "12:00:00", "110", day + "09:02:00"),
            order("NELO.2", "V", day + "08:59:00", day + "12:00:00", "90", day + "09:03:00"),
        ]
        trades, _ = self.load(rows)
        with patch.object(app.TradeReviewApp, "load_data"):
            window = app.TradeReviewApp()
        self.addCleanup(window.destroy)
        window.withdraw()
        window.trades = merge_reviews(trades, load_reviews(Path(self.temp.name) / "missing.csv"))
        window.markets = {"WIN": pd.DataFrame({"value": [1]})}
        window.trade_source_combo.configure(values=["Replay", "Simulator"])

        for source in ("Replay", "Simulator"):
            window.trade_source_var.set(source)
            window.on_trade_source_change()
            self.assertEqual(window.view_df.Source.tolist(), [source])
            self.assertIn(source, window.summary_var.get())
            self.assertEqual(window._day_values(), ["05/11/2026"])
            trade_id = window.tree.get_children()[0]
            window.tree.selection_set(trade_id)
            self.assertEqual(window.selected_trade().Source, source)
            self.assertEqual(window._group_for(window.selected_trade()).Source.tolist(), [source])

            with patch.object(app, "open_day_chart") as chart:
                window.open_day_chart()
                self.assertEqual(chart.call_args.args[2].Source.tolist(), [source])
            with patch.object(app, "make_stats_report", return_value="report") as stats:
                window.show_stats()
                self.assertEqual(stats.call_args.args[0].Source.tolist(), [source])
            with (patch.object(app.filedialog, "asksaveasfilename", return_value=str(Path(self.temp.name) / "out.pdf")),
                  patch("file_picker._load_last", return_value={}),
                  patch("file_picker._save_last"),
                  patch("pdf_export.generate_daily_trade_pdf", return_value=("out.pdf", [])) as pdf,
                  patch.object(app.messagebox, "showinfo")):
                window.export_day_pdf()
                self.assertEqual(pdf.call_args.args[0].Source.tolist(), [source])


if __name__ == "__main__":
    unittest.main()

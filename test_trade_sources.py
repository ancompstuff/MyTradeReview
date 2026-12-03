import csv
import os
import tempfile
import unittest
import warnings
from pathlib import Path
from unittest.mock import patch

import pandas as pd

import config
from data_loader import ALL_OPS_COLUMNS, load_trades
from reviews import load_reviews, merge_reviews, review_id, save_review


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

    def test_grouped_reviews_preserve_legacy_notes_and_sources(self):
        trades = pd.DataFrame([
            {"trade_id": "leg1", "Source": "Simulator", "PositionId": "entry"},
            {"trade_id": "leg2", "Source": "Simulator", "PositionId": "entry"},
            {"trade_id": "leg3", "Source": "Replay", "PositionId": "entry"},
        ])
        path = Path(self.temp.name) / "reviews.csv"
        save_review(path, "leg1", "A", "first", "old tag", "first note")
        save_review(path, "leg2", "B", "second", "new tag", "second note")
        reviews = load_reviews(path)
        reviews.loc[reviews.trade_id == "leg1", "updated_at"] = "2026-01-01"
        reviews.loc[reviews.trade_id == "leg2", "updated_at"] = "2026-01-02"
        result = merge_reviews(trades, reviews).set_index("trade_id")
        for leg in ("leg1", "leg2"):
            self.assertEqual(result.loc[leg, "notes"], "first note\n\nsecond note")
            self.assertEqual(result.loc[leg, "process_grade"], "B")
            self.assertEqual(result.loc[leg, "setup"], "second")
        self.assertEqual(result.loc["leg3", "notes"], "")

        reviews.to_csv(path, index=False)
        save_review(path, review_id(trades.iloc[1]), "C", "shared", "", "combined\n\nnew")
        saved = load_reviews(path)
        self.assertEqual(set(saved.trade_id), {"leg1", "leg2", review_id(trades.iloc[0])})
        result = merge_reviews(trades, saved).set_index("trade_id")
        self.assertEqual(result.loc["leg1", "notes"], "combined\n\nnew")
        self.assertEqual(result.loc["leg2", "notes"], "combined\n\nnew")
        self.assertEqual(result.loc["leg3", "notes"], "")

    @unittest.skipUnless(os.environ.get("DISPLAY"), "GUI test requires a display")
    def test_chart_review_appends_notes(self):
        import tkinter as tk
        from tkinter import ttk
        import app

        day = "05/11/2026 "
        trades, _ = self.load([
            order("NELO.1", "C", day + "09:00:00", day + "09:00:01", "100"),
            order("NELO.2", "V", day + "09:01:00", day + "09:01:01", "110"),
        ])
        second = trades.iloc[0].copy()
        second["trade_id"] = "another-leg"
        trades = pd.concat([trades, pd.DataFrame([second])], ignore_index=True)
        path = Path(self.temp.name) / "reviews.csv"
        save_review(path, trades.iloc[0].trade_id, "B - Acceptable", "setup", "", "earlier")
        with patch.object(app.TradeReviewApp, "load_data"):
            window = app.TradeReviewApp()
        self.addCleanup(window.destroy)
        for after_id in window.tk.call("after", "info"):
            window.after_cancel(after_id)
        window.withdraw()
        window.reviews_file = path
        window.trades = merge_reviews(trades, load_reviews(path))
        window.trade_source_var.set("Simulator")
        window.apply_filters()
        window.tree.selection_set(trades.iloc[0].trade_id)

        chart = tk.Toplevel(window)
        body = ttk.Frame(chart)
        body.pack()
        window._add_chart_review_panel(chart, body, window.trades.iloc[0])
        sidebar = body.winfo_children()[0]
        toggle, panel = sidebar.winfo_children()
        fields = panel.winfo_children()
        notes = [field for field in fields if isinstance(field, tk.Text)][0]
        self.assertEqual(len([field for field in fields if isinstance(field, tk.Text)]), 1)
        grade = [field for field in fields if isinstance(field, ttk.Combobox)][0]
        setup = [field for field in fields if isinstance(field, ttk.Combobox)][1]
        self.assertEqual(list(setup.cget("values")), config.SETUPS)
        self.assertEqual(str(setup.cget("state")), "normal")
        save_button = [field for field in fields if isinstance(field, ttk.Button)][0]
        self.assertEqual(notes.get("1.0", "end-1c"), "earlier")

        toggle.invoke()
        self.assertFalse(panel.winfo_manager())
        toggle.invoke()
        self.assertTrue(panel.winfo_manager())
        grade.set("A - Good process")
        notes.delete("1.0", tk.END)
        notes.insert("1.0", "corrected earlier\n\nnew note")
        save_button.invoke()
        self.assertEqual(notes.get("1.0", "end-1c"), "corrected earlier\n\nnew note")
        self.assertTrue(chart.save_pending_review())
        self.assertEqual(window.trades.notes.tolist(), ["corrected earlier\n\nnew note"] * 2)
        self.assertEqual(window.trades.process_grade.tolist(), ["A - Good process"] * 2)

        notes.insert(tk.END, "\n\none more")
        save_button.invoke()
        self.assertEqual(notes.get("1.0", "end-1c"),
                         "corrected earlier\n\nnew note\n\none more")
        self.assertEqual(len(load_reviews(path)), 2)
        notes.delete("1.0", tk.END)
        self.assertTrue(chart.save_pending_review())
        self.assertEqual(window.trades.notes.tolist(), [""] * 2)
        shared_review = load_reviews(path).set_index("trade_id").loc[review_id(trades.iloc[0])]
        self.assertEqual(shared_review["notes"], "")
        notes.insert("1.0", "corrected earlier\n\nnew note\n\none more")
        save_button.invoke()
        chart.destroy()

        from matplotlib.figure import Figure
        window.markets = {"WIN": pd.DataFrame({"value": [1]})}
        with patch("charting._create_group_trade_figure", return_value=Figure()):
            window.open_selected_chart()
        window.update()
        chart = next(child for child in window.winfo_children() if isinstance(child, tk.Toplevel))
        sidebar_panels = [
            widget for body_frame in chart.winfo_children()
            for sidebar in body_frame.winfo_children()
            for widget in sidebar.winfo_children()
            if isinstance(widget, ttk.LabelFrame) and widget.cget("text") == "Entry review"
        ]
        self.assertEqual(len(sidebar_panels), 1)
        fields = sidebar_panels[0].winfo_children()
        combos = [field for field in fields if isinstance(field, ttk.Combobox)]
        notes = [field for field in fields if isinstance(field, tk.Text)][0]
        self.assertEqual(len([field for field in fields if isinstance(field, tk.Text)]), 1)
        self.assertEqual(combos[0].get(), "A - Good process")
        self.assertEqual(combos[1].get(), "setup")
        self.assertEqual(notes.get("1.0", "end-1c"),
                         "corrected earlier\n\nnew note\n\none more")
        chart.destroy()

        reloaded_trades, _ = self.load([
            order("NELO.1", "C", day + "09:00:00", day + "09:00:01", "100"),
            order("NELO.2", "V", day + "09:01:00", day + "09:01:01", "110"),
        ])
        reloaded = merge_reviews(reloaded_trades, load_reviews(path)).iloc[0]
        self.assertEqual(reloaded["process_grade"], "A - Good process")
        self.assertEqual(reloaded["setup"], "setup")
        self.assertEqual(reloaded["notes"], "corrected earlier\n\nnew note\n\none more")

    @unittest.skipUnless(os.environ.get("DISPLAY"), "GUI test requires a display")
    def test_chart_navigation_autosaves_and_blocks_on_error(self):
        import tkinter as tk
        from tkinter import ttk
        import app

        day = "05/11/2026 "
        trades, _ = self.load([
            order("NELO.1", "C", day + "09:00:00", day + "09:00:01", "100"),
            order("NELO.2", "V", day + "09:01:00", day + "09:01:01", "110"),
            order("NELO.3", "C", day + "09:02:00", day + "09:02:01", "100"),
            order("NELO.4", "V", day + "09:03:00", day + "09:03:01", "110"),
        ])
        path = Path(self.temp.name) / "reviews.csv"
        with patch.object(app.TradeReviewApp, "load_data"):
            window = app.TradeReviewApp()
        self.addCleanup(window.destroy)
        for after_id in window.tk.call("after", "info"):
            window.after_cancel(after_id)
        window.withdraw()
        window.reviews_file = path
        window.trades = merge_reviews(trades, load_reviews(path))
        window.trade_source_var.set("Simulator")
        window.apply_filters()
        first, second = window.tree.get_children()

        def chart_for(trade_id):
            window.tree.selection_set(trade_id)
            chart = tk.Toplevel(window)
            body = ttk.Frame(chart)
            body.pack()
            trade = window.trades.loc[window.trades.trade_id == trade_id].iloc[0]
            window._add_chart_review_panel(chart, body, trade)
            panel = body.winfo_children()[0].winfo_children()[1]
            combos = [w for w in panel.winfo_children() if isinstance(w, ttk.Combobox)]
            notes_fields = [w for w in panel.winfo_children() if isinstance(w, tk.Text)]
            self.assertEqual(len(notes_fields), 1)
            notes = notes_fields[0]
            return chart, combos, notes

        with patch.object(window, "open_selected_chart") as open_chart:
            chart, fields, notes = chart_for(first)
            fields[0].set("A - Good process")
            fields[1].set("Buy support")
            notes.insert("1.0", "first note")
            window._navigate_chart(first, 1, chart)
            self.assertFalse(chart.winfo_exists())
            self.assertEqual(window.tree.selection()[0], second)
            self.assertEqual(open_chart.call_count, 1)
            saved = load_reviews(path).iloc[0]
            self.assertEqual((saved["process_grade"], saved["setup"], saved["notes"]),
                             ("A - Good process", "Buy support", "first note"))

            chart, fields, notes = chart_for(second)
            notes.insert("1.0", "second note")
            with patch.object(app, "save_review", side_effect=OSError("disk full")), \
                    patch.object(app.messagebox, "showerror") as error:
                window._navigate_chart(second, -1, chart)
                error.assert_called_once()
            self.assertTrue(chart.winfo_exists())
            self.assertEqual(notes.get("1.0", "end-1c"), "second note")
            self.assertEqual(window.tree.selection()[0], second)
            self.assertEqual(open_chart.call_count, 1)
            window._navigate_chart(second, -1, chart)
            self.assertEqual(window.tree.selection()[0], first)
            self.assertEqual(open_chart.call_count, 2)
            self.assertIn("second note", load_reviews(path)["notes"].tolist())

            chart, fields, notes = chart_for(first)
            notes.insert(tk.END, "\n\nextra note")
            save_button = next(w for w in notes.master.winfo_children() if isinstance(w, ttk.Button))
            save_button.invoke()
            with patch.object(window, "_save_trade_review") as save:
                window._navigate_chart(first, 1, chart)
                save.assert_not_called()
            self.assertIn("first note\n\nextra note", load_reviews(path)["notes"].tolist())

            chart, fields, notes = chart_for(first)
            notes.insert(tk.END, "\n\nclosing note")
            with patch.object(app, "save_review", side_effect=OSError("disk full")), \
                    patch.object(app.messagebox, "showerror") as error, \
                    patch.object(app.messagebox, "askyesno") as confirm:
                chart.tk.call(chart.protocol("WM_DELETE_WINDOW"))
                error.assert_called_once()
                confirm.assert_not_called()
            self.assertTrue(chart.winfo_exists())
            self.assertEqual(notes.get("1.0", "end-1c"),
                             "first note\n\nextra note\n\nclosing note")
            with patch.object(app.messagebox, "askyesno") as confirm:
                chart.tk.call(chart.protocol("WM_DELETE_WINDOW"))
                confirm.assert_not_called()
            self.assertFalse(chart.winfo_exists())
            self.assertIn("first note\n\nextra note\n\nclosing note",
                          load_reviews(path)["notes"].tolist())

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
                  patch("pdf_email.send_pdf_email"),
                  patch.object(app.messagebox, "showinfo")):
                window.export_day_pdf()
                self.assertEqual(pdf.call_args.args[0].Source.tolist(), [source])


if __name__ == "__main__":
    unittest.main()

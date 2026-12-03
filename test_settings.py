import os
import runpy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

import config
import file_picker


class SettingsTests(unittest.TestCase):
    def test_default_paths_follow_external_directory_availability(self):
        config_path = Path(config.__file__).resolve()
        for external_exists in (False, True):
            with self.subTest(external_exists=external_exists), patch.object(Path, "exists", return_value=external_exists):
                settings = runpy.run_path(str(config_path))
            base = Path(r"G:\TradingSystemTesting") if external_exists else config_path.parent
            data_name = "Trade_by_trade_for_Python" if external_exists else "data"
            output_name = "Review_pdf" if external_exists else "output"
            self.assertEqual(settings["BASE_DIR"], base)
            self.assertEqual(settings["DATA_DIR"], base / data_name)
            self.assertEqual(settings["OUTPUT_DIR"], base / output_name)
            self.assertEqual(settings["SETTINGS_FILE"], base / "last_selection.json")
            self.assertEqual(settings["REVIEWS_FILE"], base / output_name / "trade_reviews.csv")
            self.assertEqual(settings["TICK_CACHE_DIR"], base / "cache" / "ticks")

    @unittest.skipUnless(os.environ.get("DISPLAY"), "GUI test requires a display")
    def test_setup_choices_and_custom_values_save(self):
        import app

        with tempfile.TemporaryDirectory() as tmp, patch.object(app.TradeReviewApp, "load_data"):
            window = app.TradeReviewApp()
            try:
                window.withdraw()
                window.reviews_file = Path(tmp) / "reviews.csv"
                window.trades = pd.DataFrame([{"trade_id": "trade-1"}])
                trade = pd.Series({"trade_id": "trade-1"})
                review = next(w for w in window.winfo_children() if isinstance(w, app.ttk.LabelFrame))
                setup = next(w for w in review.winfo_children()
                             if isinstance(w, app.ttk.Combobox) and str(w.cget("textvariable")) == str(window.setup_var))
                self.assertEqual(list(setup.cget("values")), config.SETUPS)
                self.assertEqual(str(setup.cget("state")), "normal")
                with (patch.object(window, "selected_trade", return_value=trade),
                      patch.object(window, "apply_filters")):
                    for value in ("Buy support", "Custom setup", ""):
                        if value == "Buy support":
                            setup.current(1)
                        else:
                            window.setup_var.set(value)
                        window.save_current_review()
                        self.assertEqual(app.load_reviews(window.reviews_file).iloc[0]["setup"], value)
            finally:
                window.destroy()

    def test_saving_input_settings_preserves_pdf_directory(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(config, "SETTINGS_FILE", Path(tmp) / "settings.json"):
            file_picker._save_last({"pdf_output_dir": "/chosen/folder", "market_choice": "WINFUT"})
            file_picker._save_last({"market_choice": "WDOFUT"})
            self.assertEqual(file_picker._load_last(), {
                "pdf_output_dir": "/chosen/folder", "market_choice": "WDOFUT"
            })

    @unittest.skipUnless(os.environ.get("DISPLAY"), "GUI test requires a display")
    def test_picker_returns_and_remembers_15min_files(self):
        import tkinter as tk

        with tempfile.TemporaryDirectory() as tmp, patch.object(config, "SETTINGS_FILE", Path(tmp) / "settings.json"):
            root = Path(tmp)
            for name in ("trades.csv", "market.csv", "dollar.csv", "win.csv"):
                (root / name).touch()
            file_picker._save_last({
                "trades_file": str(root / "trades.csv"),
                "market_file": str(root / "market.csv"),
                "dollar_15_file": str(root / "dollar.csv"),
                "win_15_file": str(root / "win.csv"),
            })
            parent = tk.Tk()
            parent.withdraw()
            try:
                def load():
                    top = next(w for w in parent.winfo_children() if isinstance(w, tk.Toplevel))
                    for frame in top.winfo_children():
                        for child in frame.winfo_children():
                            for button in child.winfo_children():
                                if isinstance(button, file_picker.ttk.Button) and button.cget("text") == "Load":
                                    button.invoke()
                                    return
                parent.after(50, load)
                result = file_picker.ask_for_files(parent)
                self.assertEqual(result[-1], {"DOLLAR": root / "dollar.csv", "WIN": root / "win.csv"})
                self.assertEqual(file_picker._load_last()["dollar_15_file"], str(root / "dollar.csv"))
                self.assertEqual(file_picker._load_last()["win_15_file"], str(root / "win.csv"))
            finally:
                parent.destroy()

    @unittest.skipUnless(os.environ.get("DISPLAY"), "GUI test requires a display")
    def test_pdf_directory_survives_reload_and_is_used_by_next_export(self):
        import app

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            trades = root / "trades.csv"
            market = root / "market.csv"
            trades.touch()
            market.touch()
            pdf_dir = root / "pdfs"
            pdf_dir.mkdir()
            with (patch.object(config, "SETTINGS_FILE", root / "settings.json"),
                  patch.object(app.TradeReviewApp, "load_data")):
                window = app.TradeReviewApp()
                try:
                    window.withdraw()
                    window.trades = pd.DataFrame([{
                        "Source": "Simulator", "Date": pd.Timestamp("2026-11-24").date()
                    }])
                    window.trade_source_var.set("Simulator")
                    window.day_var.set("24/11/2026")
                    file_picker._save_last({
                        "trades_file": str(trades), "market_file": str(market),
                        "market_choice": "WINFUT", "source": "minute",
                        "reviews_file": str(root / "reviews.csv"),
                    })
                    pdf_path = str(pdf_dir / "review.pdf")
                    with (patch.object(app.filedialog, "asksaveasfilename", return_value=pdf_path) as dialog,
                          patch("pdf_export.generate_daily_trade_pdf", return_value=(pdf_path, [])) as generate_pdf,
                          patch("pdf_email.send_pdf_email") as send_email,
                          patch.object(app.messagebox, "showinfo"),
                          patch.object(app.messagebox, "showwarning") as warning):
                        window.export_day_pdf()
                        self.assertFalse(generate_pdf.call_args.kwargs["include_review_data"])
                        send_email.assert_called_once_with(pdf_path, "Daily Review")

                        def load_picker():
                            for top in window.winfo_children():
                                if isinstance(top, app.tk.Toplevel) and top.title() == "Select input files":
                                    for frame in top.winfo_children():
                                        for child in frame.winfo_children():
                                            for button in child.winfo_children():
                                                if isinstance(button, app.ttk.Button) and button.cget("text") == "Load":
                                                    button.invoke()
                                                    return

                        window.after(50, load_picker)
                        self.assertIsNotNone(file_picker.ask_for_files(window))
                        self.assertEqual(file_picker._load_last()["pdf_output_dir"], str(pdf_dir))
                        window.export_day_pdf()
                        self.assertEqual(dialog.call_args.kwargs["initialdir"], str(pdf_dir))
                        window.export_reviewed_charts()
                        self.assertTrue(generate_pdf.call_args.kwargs["include_review_data"])
                        self.assertEqual(dialog.call_args.kwargs["initialfile"],
                                         "2026-11-24 - Simulator Reviewed Charts.pdf")
                        self.assertEqual(send_email.call_args.args,
                                         (pdf_path, "Reviewed Charts"))

                        send_email.side_effect = RuntimeError("SMTP is not configured")
                        window.export_day_pdf()
                        self.assertEqual(warning.call_args.args[0], "PDF saved; email not sent")
                        self.assertIn(pdf_path, warning.call_args.args[1])
                finally:
                    window.destroy()


if __name__ == "__main__":
    unittest.main()

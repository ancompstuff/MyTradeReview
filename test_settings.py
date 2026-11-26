import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

import config
import file_picker


class SettingsTests(unittest.TestCase):
    def test_saving_input_settings_preserves_pdf_directory(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(config, "SETTINGS_FILE", Path(tmp) / "settings.json"):
            file_picker._save_last({"pdf_output_dir": "/chosen/folder", "market_choice": "WINFUT"})
            file_picker._save_last({"market_choice": "WDOFUT"})
            self.assertEqual(file_picker._load_last(), {
                "pdf_output_dir": "/chosen/folder", "market_choice": "WDOFUT"
            })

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
                          patch("pdf_export.generate_daily_trade_pdf", return_value=(pdf_path, [])),
                          patch.object(app.messagebox, "showinfo")):
                        window.export_day_pdf()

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
                finally:
                    window.destroy()


if __name__ == "__main__":
    unittest.main()

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd
from matplotlib.figure import Figure
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.backends.backend_pdf import PdfPages

from charting import create_15min_figure
from data_loader import load_15min_markets
from pdf_export import generate_daily_trade_pdf


class FifteenMinuteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.files = {}
        for key, asset in (("DOLLAR", "DOLPRO"), ("WIN", "WINFUT")):
            path = self.root / f"{key}.csv"
            path.write_text(
                "Ativo;Data;Hora;Abertura;Maximo;Minimo;Fechamento;Volume;Quantidade\n"
                f"{asset};24/11/2026;09:15:00;100,0;102,0;99,0;101,0;500,0;5\n"
                f"{asset};24/11/2026;09:00:00;98,0;101,0;97,0;100,0;400,0;4\n"
                f"{asset};23/11/2026;17:00:00;95,0;99,0;94,0;98,0;300,0;3\n",
                encoding="utf-8",
            )
            self.files[key] = path
        self.markets = load_15min_markets(self.files)
        self.day = pd.Timestamp("2026-11-24").date()

    def test_load_and_plot_selected_day(self):
        self.assertEqual(self.markets["DOLLAR"]["Close"].tolist(), [98, 100, 101])
        fig = create_15min_figure(self.markets["DOLLAR"], self.day, "Dollar")
        FigureCanvasAgg(fig).draw()
        self.assertEqual(len(fig.axes[0].patches), 2)
        self.assertEqual(fig._suptitle.get_text(), "Dollar 15-minute chart - 24/11/2026")
        with self.assertRaisesRegex(ValueError, "No Dollar 15-minute data"):
            create_15min_figure(self.markets["DOLLAR"], pd.Timestamp("2026-11-25").date(), "Dollar")
        with self.assertRaisesRegex(ValueError, "does not contain only DOLLAR"):
            load_15min_markets({"DOLLAR": self.files["WIN"]})

    def test_daily_pdf_page_order_and_missing_date(self):
        trades = pd.DataFrame([{
            "EntryDT": pd.Timestamp("2026-11-24 09:00"),
            "ExitDT": pd.Timestamp("2026-11-24 09:05"),
            "Root": "WIN", "Ativo": "WIN", "Source": "Simulator",
        }])
        titles = []

        class RecordingPdf(PdfPages):
            def savefig(self, figure, **kwargs):
                titles.append(figure._suptitle.get_text() if figure._suptitle else
                              (figure.texts[0].get_text() if figure.texts else ""))
                super().savefig(figure, **kwargs)

        def figure(title):
            fig = Figure()
            fig.suptitle(title)
            return fig

        with (patch("pdf_export.PdfPages", RecordingPdf),
              patch("charting.create_day_figure", side_effect=lambda *a: figure("overview")),
              patch("stats.create_stats_figure", side_effect=lambda *a: figure("statistics")),
              patch("charting.create_trade_figure", side_effect=lambda *a: figure("trade"))):
            output, warnings = generate_daily_trade_pdf(
                trades, {"WIN": self.markets["WIN"]}, self.root / "day.pdf",
                markets_15min=self.markets,
            )
            self.assertTrue(output.is_file())
            self.assertEqual(warnings, [])
            self.assertEqual(titles, [
                "overview", "Dollar 15-minute chart - 24/11/2026",
                "WINFUT 15-minute chart - 24/11/2026", "statistics", "trade",
            ])
            titles.clear()
            _, warnings = generate_daily_trade_pdf(
                trades, {"WIN": self.markets["WIN"]}, self.root / "missing.pdf",
                markets_15min={"DOLLAR": self.markets["DOLLAR"].iloc[:1]},
            )
            self.assertEqual(titles, [
                "overview", "Dollar 15-minute chart", "WINFUT 15-minute chart", "statistics", "trade",
            ])
            self.assertEqual(warnings, [
                "No Dollar 15-minute data for 24/11/2026.", "No WINFUT 15-minute file loaded.",
            ])

    @unittest.skipUnless(os.environ.get("DISPLAY"), "GUI test requires a display")
    def test_buttons_use_selected_day_and_separate_markets(self):
        import app

        with patch.object(app.TradeReviewApp, "load_data"):
            window = app.TradeReviewApp()
        self.addCleanup(window.destroy)
        for after_id in window.tk.call("after", "info"):
            window.after_cancel(after_id)
        window.withdraw()
        window.markets_15min = self.markets
        window.trades = pd.DataFrame([{"Date": self.day, "Source": "Simulator"}])
        window.trade_source_var.set("Simulator")
        window.day_var.set("24/11/2026")
        with patch.object(app, "open_15min_chart") as chart:
            window.open_15min_chart("DOLLAR")
            self.assertIs(chart.call_args.args[1], self.markets["DOLLAR"])
            self.assertEqual(chart.call_args.args[2:], (self.day, "Dollar"))
            window.open_15min_chart("WIN")
            self.assertIs(chart.call_args.args[1], self.markets["WIN"])
            self.assertEqual(chart.call_args.args[2:], (self.day, "WINFUT"))


if __name__ == "__main__":
    unittest.main()

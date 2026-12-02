import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd
from matplotlib.figure import Figure
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.backends.backend_pdf import PdfPages

from charting import create_market_figure
from data_loader import load_15min_markets, load_market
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
        fig = create_market_figure(self.markets["DOLLAR"], "Dollar")
        FigureCanvasAgg(fig).draw()
        self.assertEqual(len(fig.axes[0].patches), 3)
        self.assertEqual(fig._suptitle.get_text(), "Dollar - 3 bars, 23/11/2026 17:00 to 24/11/2026 09:15")
        with self.assertRaisesRegex(ValueError, "must start with DOLPRO"):
            load_15min_markets({"DOLLAR": self.files["WIN"]})

    def test_daily_exports_for_both_markets(self):
        for key, asset in (("WIN", "INDFUT"), ("DOLLAR", "DOLFUT")):
            path = self.root / f"{asset}.csv"
            path.write_text(
                "Ativo;Data;Abertura;Máximo;Mínimo;Fechamento;Volume;Quantidade\n"
                f"{asset};19/11/26;169.870;169.950;167.230;167.605;783.279,00;23.226\n"
                f"{asset};18/11/2026;171.105;171.780;168.560;168.970;777.538,00;22.858\n",
                encoding="cp1252",
            )
            market = load_15min_markets({key: path})[key]
            self.assertEqual(market["DateTime"].tolist(), [
                pd.Timestamp("2026-11-18"), pd.Timestamp("2026-11-19")
            ])
            self.assertEqual(market["Open"].tolist(), [171105, 169870])
            self.assertEqual(market["Close"].tolist(), [168970, 167605])
            self.assertEqual(market["Quantity"].tolist(), [22858, 23226])
            fig = create_market_figure(market, key)
            FigureCanvasAgg(fig).draw()
            self.assertEqual(len(fig.axes[0].patches), 2)
            self.assertEqual(fig._suptitle.get_text(), f"{key} - 2 bars, 18/11/2026 to 19/11/2026")
            self.assertEqual([x.get_text() for x in fig.axes[-1].get_xticklabels()],
                             ["18/11/26", "19/11/26"])

    def test_daily_export_missing_column_rejected(self):
        path = self.root / "incomplete.csv"
        path.write_text("Ativo;Data;Hora;Abertura;Maximo;Minimo;Fechamento;Volume\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "daily or intraday OHLC"):
            load_market(path)

    def test_daily_pdf_page_order_and_missing_file(self):
        trades = pd.DataFrame([{
            "EntryDT": pd.Timestamp("2026-11-24 09:00"),
            "ExitDT": pd.Timestamp("2026-11-24 09:05"),
            "Root": "WIN", "Ativo": "WIN", "Source": "Simulator",
        }])
        titles = []
        saved_figures = []

        class RecordingPdf(PdfPages):
            def savefig(self, figure, **kwargs):
                saved_figures.append(figure)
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
                "overview", "Dollar - 3 bars, 23/11/2026 17:00 to 24/11/2026 09:15",
                "WINFUT - 3 bars, 23/11/2026 17:00 to 24/11/2026 09:15", "statistics", "trade",
            ])
            titles.clear()
            saved_figures.clear()
            reviewed_trades = trades.assign(
                process_grade="B - Acceptable", setup="Buy support",
                mistake_tag="Chasing", notes="Waited for confirmation.",
            )
            generate_daily_trade_pdf(
                reviewed_trades, {"WIN": self.markets["WIN"]}, self.root / "reviewed.pdf",
                markets_15min=self.markets, include_review_data=True,
            )
            self.assertEqual(len(saved_figures), 5)
            review_panel = saved_figures[-1].axes[-1]
            self.assertEqual(len(review_panel.patches), 4)
            panel_text = [text.get_text() for text in review_panel.texts]
            for value in ("Entry review", "Grade", "B - Acceptable", "Setup", "Buy support",
                          "Primary tag", "Chasing", "Notes"):
                self.assertIn(value, panel_text)
            notes_text = next(text for text in panel_text if text.startswith("Waited"))
            self.assertEqual(" ".join(notes_text.split()), "Waited for confirmation.")
            FigureCanvasAgg(saved_figures[-1]).draw()
            renderer = saved_figures[-1].canvas.get_renderer()
            for text in review_panel.texts:
                box = text.get_window_extent(renderer)
                self.assertGreaterEqual(box.x0, review_panel.bbox.x0)
                self.assertLessEqual(box.x1, review_panel.bbox.x1)
                self.assertGreaterEqual(box.y0, review_panel.bbox.y0)
                self.assertLessEqual(box.y1, review_panel.bbox.y1)
            for value, box in zip(("B - Acceptable", "Buy support", "Chasing"),
                                  review_panel.patches):
                text = next(text for text in review_panel.texts if text.get_text() == value)
                self.assertTrue(box.get_window_extent(renderer).contains(
                    *text.get_window_extent(renderer).get_points().mean(axis=0)))

            titles.clear()
            saved_figures.clear()
            generate_daily_trade_pdf(
                trades, {"WIN": self.markets["WIN"]}, self.root / "unreviewed.pdf",
                markets_15min=self.markets, include_review_data=True,
            )
            review_panel = saved_figures[-1].axes[-1]
            self.assertEqual(len(review_panel.patches), 4)
            self.assertIn("Unreviewed", [text.get_text() for text in review_panel.texts])
            self.assertNotIn("Buy support", [text.get_text() for text in review_panel.texts])

            titles.clear()
            _, warnings = generate_daily_trade_pdf(
                trades, {"WIN": self.markets["WIN"]}, self.root / "missing.pdf",
                markets_15min={"DOLLAR": self.markets["DOLLAR"]},
            )
            self.assertEqual(titles[2], "WINFUT chart")
            self.assertEqual(warnings, ["No WINFUT file loaded."])

    def test_reviewed_export_uses_grouped_chart_and_scalp_labels(self):
        trades = pd.DataFrame([{
            "EntryDT": pd.Timestamp("2026-11-24 09:00"),
            "ExitDT": pd.Timestamp("2026-11-24 09:05"),
            "Root": "WIN", "Ativo": "WIN", "Source": "Simulator", "PositionId": "p1",
        }] * 2)

        def chart(*args, **kwargs):
            fig = Figure()
            axis = fig.add_subplot()
            axis.set_axis_off()
            axis.text(0.1, 0.9, "ENTRY")
            return fig

        with (patch("charting.create_day_figure", side_effect=chart),
              patch("stats.create_stats_figure", side_effect=chart),
              patch("charting._create_group_trade_figure", side_effect=chart) as grouped,
              patch("charting.create_scalp_figure", side_effect=chart) as scalp,
              patch("tick_loader.prepare_scalp_bars", return_value=(None, None, None))):
            _, problems = generate_daily_trade_pdf(
                trades, {"WIN": self.markets["WIN"]}, self.root / "minute.pdf",
                markets_15min=self.markets, include_review_data=True,
            )
            self.assertEqual(problems, [])
            self.assertEqual(len(grouped.call_args.args[2]), 2)
            grouped.reset_mock()
            with patch("config.SCALP_AUTO_MAX_SEC", 600):
                _, problems = generate_daily_trade_pdf(
                    trades, {"WIN": self.markets["WIN"]}, self.root / "scalp.pdf",
                    tick_parquet=self.root / "ticks.parquet",
                    markets_15min=self.markets, include_review_data=True,
                )
            self.assertEqual(problems, [])
            self.assertTrue(scalp.call_args.kwargs["include_trade_labels"])
            self.assertEqual(len(scalp.call_args.kwargs["group"]), 2)
            grouped.assert_not_called()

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
        with patch.object(app, "open_market_chart") as chart:
            window.open_15min_chart("DOLLAR")
            self.assertIs(chart.call_args.args[1], self.markets["DOLLAR"])
            self.assertEqual(chart.call_args.args[2], "Dollar")
            window.open_15min_chart("WIN")
            self.assertIs(chart.call_args.args[1], self.markets["WIN"])
            self.assertEqual(chart.call_args.args[2], "WINFUT")


if __name__ == "__main__":
    unittest.main()

import csv
import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import matplotlib.pyplot as plt
import pandas as pd
from matplotlib.backends.backend_agg import FigureCanvasAgg

import config
import tick_loader
from charting import (
    _add_bollinger_bands, _create_group_trade_figure, create_day_figure,
    create_scalp_figure, create_trade_figure, open_day_chart,
)
from data_loader import ALL_OPS_COLUMNS, add_market_indicators, load_trades
from pdf_export import _format_pdf_times, generate_daily_trade_pdf
from reviews import load_reviews, merge_reviews
from test_trade_sources import order


class BollingerBandTests(unittest.TestCase):
    def test_bands_use_twenty_closes_and_population_standard_deviation(self):
        closes = pd.Series(range(25), dtype=float)
        bars = _add_bollinger_bands(pd.DataFrame({"Close": closes}))

        self.assertTrue(bars["BBUpper"].iloc[:19].isna().all())
        self.assertTrue(bars["BBLower"].iloc[:19].isna().all())
        mean = closes.iloc[:20].mean()
        deviation = closes.iloc[:20].std(ddof=0)
        self.assertAlmostEqual(bars["BBUpper"].iloc[19], mean + 2 * deviation)
        self.assertAlmostEqual(bars["BBLower"].iloc[19], mean - 2 * deviation)


class TickDateTests(unittest.TestCase):
    def test_scalp_vwap_uses_all_session_ticks_and_resets_each_day(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tick_file = root / "ticks.csv"
            tick_file.write_text(
                "Ativo;Data;Hora;Comprador;Preço;Quantidade;Vendedor;Tipo\n"
                "WINFUT;24/11/26;09:00:01;Buyer;100;2;Seller;Comprador\n"
                "WINFUT;24/11/26;09:00:09;Buyer;110;1;Seller;Vendedor\n"
                "WINFUT;24/11/26;09:00:09;Buyer;120;3;Seller;RLP\n"
                "WINFUT;25/11/26;09:00:09;Buyer;200;2;Seller;Comprador\n",
                encoding="latin-1",
            )
            with (patch.object(config, "TICK_CACHE_DIR", root / "cache"),
                  patch.object(config, "SCALP_PRE_SEC", 1),
                  patch.object(config, "SCALP_POST_SEC", 2),
                  patch.object(config, "SCALP_CONTEXT_SEC", 1),
                  patch.object(config, "SCALP_MIN_VIEW_SEC", 2)):
                parquet = tick_loader.ensure_parquet(tick_file)
                for date, expected in (("2026-11-24", 670 / 6), ("2026-11-25", 200)):
                    entry = pd.Timestamp(f"{date} 09:00:09")
                    trade = pd.Series({"EntryDT": entry, "ExitDT": entry})
                    bars, _, _ = tick_loader.prepare_scalp_bars(parquet, trade, 1)
                    at_tick = bars.loc[bars["DateTime"] == entry, "VWAP"].iloc[0]
                    self.assertAlmostEqual(at_tick, expected)
                    before_tick = bars.loc[bars["DateTime"] == entry - pd.Timedelta(seconds=1), "VWAP"].iloc[0]
                    if date == "2026-11-24":
                        self.assertEqual(before_tick, 100)
                    else:
                        self.assertTrue(pd.isna(before_tick))
                    after_tick = bars.loc[bars["DateTime"] == entry + pd.Timedelta(seconds=1), "VWAP"].iloc[0]
                    self.assertAlmostEqual(after_tick, expected)

    def test_tick_year_formats_rebuild_cache_and_support_review_charts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tick_file = root / "ticks.csv"
            tick_file.write_text(
                "Ativo;Data;Hora;Comprador;Preço;Quantidade;Vendedor;Tipo\n"
                "WINFUT;24/11/26;09:00:10;Buyer;165285;5;Seller;Comprador\n"
                "WINFUT;24/11/26;09:01:10;Buyer;165290;2;Seller;Vendedor\n"
                "WINFUT;25/11/2026;09:00:00;Buyer;165300;1;Seller;Comprador\n",
                encoding="latin-1",
            )
            trades_file = root / "trades.csv"
            with trades_file.open("w", newline="", encoding="utf-8") as handle:
                writer = csv.writer(handle, delimiter=";")
                writer.writerow(ALL_OPS_COLUMNS)
                for rows in (
                    order("NELO.1", "C", "24/11/2026 09:00:00", "24/11/2026 09:00:10",
                          "165.285,00", "24/11/2026 09:00:10"),
                    order("NELO.2", "V", "24/11/2026 09:01:00", "24/11/2026 09:01:10",
                          "165.290,00", "24/11/2026 09:01:10"),
                ):
                    writer.writerows(rows)

            cache = root / "cache"
            cache.mkdir()
            st = tick_file.stat()
            old_key = f"{tick_file.resolve()}|{st.st_size}|{int(st.st_mtime)}"
            old_hash = hashlib.sha1(old_key.encode("utf-8")).hexdigest()[:12]
            old_cache = cache / f"{tick_file.stem}_{old_hash}.parquet"
            old_cache.write_bytes(b"old cached data")
            with patch.object(config, "TICK_CACHE_DIR", cache):
                parquet = tick_loader.ensure_parquet(tick_file)
                self.assertNotEqual(parquet, old_cache)
                self.assertEqual(tick_loader.ensure_parquet(tick_file), parquet)
                bars = tick_loader.minute_bars(parquet)
                self.assertEqual(
                    bars["DateTime"].tolist(),
                    [pd.Timestamp("2026-11-24 09:00:00"), pd.Timestamp("2026-11-24 09:01:00"),
                     pd.Timestamp("2026-11-25 09:00:00")],
                )
                market = add_market_indicators(bars)
                trades = merge_reviews(load_trades(trades_file), load_reviews(root / "reviews.csv"))
                trade = trades.iloc[0]
                self.assertEqual(trade.Date, pd.Timestamp("2026-11-24").date())
                scalp_bars, view_start, view_end = tick_loader.prepare_scalp_bars(parquet, trade, 5.0)
                self.assertGreater(scalp_bars["Ticks"].sum(), 0)
                figures = (
                    create_day_figure(market, trades, trade.Date),
                    create_trade_figure(market, trade),
                    create_scalp_figure(trade, scalp_bars, view_start, view_end, 5.0),
                )
                day_fig, trade_fig, _ = figures
                day_ax = day_fig.axes[0]
                FigureCanvasAgg(day_fig).draw()
                self.assertIn("Bollinger Bands (20, 2 SD)",
                              [line.get_label() for line in day_ax.lines])
                label = next(text for text in day_ax.texts if text.get_text().startswith("#1"))
                self.assertGreater(
                    label.get_bbox_patch().get_window_extent().y0,
                    day_ax.transData.transform((0, bars["High"].iloc[:2].max()))[1],
                )
                self.assertEqual(label.xy[1], trade.EntryPrice)
                self.assertIsNotNone(label.arrow_patch)

                price_ax = trade_fig.axes[1]
                FigureCanvasAgg(trade_fig).draw()
                self.assertIn("Bollinger Bands (20, 2 SD)",
                              [line.get_label() for line in price_ax.lines])
                group_fig = _create_group_trade_figure(
                    market, trade, pd.DataFrame([trade, trade])
                )
                self.assertIn("Bollinger Bands (20, 2 SD)",
                              [line.get_label() for line in group_fig.axes[1].lines])
                summary = next(text for text in price_ax.texts if text.get_text().startswith("Realized move:"))
                self.assertLess(
                    summary.get_window_extent().y1,
                    price_ax.transData.transform((0, bars["Low"].iloc[:2].min()))[1],
                )
                self.assertIn("Capture of MFE:", summary.get_text())

                with patch("charting.tk.Toplevel"), patch("charting.ttk.Frame"), \
                        patch("charting.ttk.Button"), patch("charting.ttk.Label"), \
                        patch("charting.FigureCanvasTkAgg") as canvas, \
                        patch("charting.NavigationToolbar2Tk"):
                    open_day_chart(None, market, trades, trade.Date)
                screen_fig = canvas.call_args.args[0]
                FigureCanvasAgg(screen_fig).draw()
                screen_ax = screen_fig.axes[0]
                self.assertIn("Bollinger Bands (20, 2 SD)",
                              [line.get_label() for line in screen_ax.lines])
                screen_label = next(text for text in screen_ax.texts if text.get_text().startswith("#1"))
                self.assertGreater(
                    screen_label.get_bbox_patch().get_window_extent().y0,
                    screen_ax.transData.transform((0, bars["High"].iloc[:2].max()))[1],
                )
                plt.close(screen_fig)
                for fig in (*figures, group_fig):
                    _format_pdf_times(fig)
                    fig.canvas.draw()
                    renderer = fig.canvas.get_renderer()
                    labels = [
                        label for axis in fig.axes for label in axis.get_xticklabels()
                        if ":" in label.get_text()
                    ]
                    self.assertGreater(len(labels), 1)
                    self.assertTrue(all(label.get_rotation() == 45 for label in labels))
                    boxes = [label.get_window_extent(renderer) for label in labels]
                    self.assertTrue(all(not first.overlaps(second) for first, second in zip(boxes, boxes[1:])))
                    if fig is trade_fig:
                        self.assertTrue(all(not box.overlaps(summary.get_window_extent(renderer)) for box in boxes))
                        self.assertLess(
                            summary.get_window_extent(renderer).y1,
                            price_ax.transData.transform((0, bars["Low"].iloc[:2].min()))[1],
                        )
                    for axis in fig.axes:
                        if not axis.axison:
                            for text in axis.texts:
                                self.assertTrue(
                                    all(not box.overlaps(text.get_window_extent(renderer)) for box in boxes),
                                    f"Tick labels overlap summary: {text.get_text()}",
                                )
                    plt.close(fig)
                result, problems = generate_daily_trade_pdf(
                    trades, {"WIN": market}, root / "review.pdf", tick_parquet=parquet
                )
                self.assertTrue(result.is_file())
                self.assertEqual(problems, [
                    "No Dollar file loaded.", "No WINFUT file loaded."
                ])


if __name__ == "__main__":
    unittest.main()

import unittest
from io import BytesIO
from unittest.mock import MagicMock, patch

import numpy as np
import pandas as pd
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.backends.backend_pdf import PdfPages
from matplotlib.patches import ConnectionPatch

import config
from charting import (
    _add_bollinger_bands, _entry_volatility, _flow_state, _reference_bars, _scalp_oscillators,
    create_scalp_figure, open_scalp_chart,
)
from pdf_export import _add_review_data_panel, _format_pdf_times


class ScalpExitLabelTests(unittest.TestCase):
    def test_pdf_absorption_flow_and_title_match_interactive(self):
        start = pd.Timestamp("2026-10-23 09:20:00")
        n = 100
        bars = pd.DataFrame({
            "DateTime": pd.date_range(start, periods=n, freq="s"),
            "Open": 100.0, "High": 105.0, "Low": 95.0, "Close": 101.0,
            "Qty": 10, "Ticks": 1, "VWAP": 100.0,
            "BuyVol": 6, "SellVol": 4, "Delta": 2, "CumDelta": np.arange(n) * 2,
            "BullS": False, "BearS": False, "BullL": False, "BearL": False,
        })
        for column, first in (("BullS", 4), ("BearS", 8), ("BullL", 12), ("BearL", 16)):
            bars.loc[first:first + 2, column] = True
        trade = pd.Series({
            "Root": "WIN", "Ativo": "WIN", "Side": "LONG",
            "EntryDT": start + pd.Timedelta(seconds=30, milliseconds=123), "EntryPrice": 100.0,
            "ExitDT": start + pd.Timedelta(seconds=45, milliseconds=456),
            "ExitPrice": 105.0, "PL": 20.0,
        })
        other = trade.copy()
        other["ExitDT"] += pd.Timedelta(seconds=10)
        legs = pd.DataFrame([trade, other])
        figures = []

        def canvas_for(fig, master):
            canvas = FigureCanvasAgg(fig)
            canvas.get_tk_widget = lambda: MagicMock()
            figures.append(fig)
            return canvas

        def bands(axis):
            return [(patch.get_alpha(), patch.get_facecolor(), patch.get_path().vertices.tolist())
                    for patch in axis.patches if patch.get_alpha() in (0.13, 0.55)]

        for enabled in (False, True):
            with (patch.object(config, "SHOW_ABSORPTION_BANDS", enabled),
                  patch.object(config, "SHOW_FLOW_TEXT", enabled),
                  patch("charting.tk.Toplevel"), patch("charting._add_nav_bar"),
                  patch("charting._chart_area"),
                  patch("charting.FigureCanvasTkAgg", side_effect=canvas_for),
                  patch("charting.NavigationToolbar2Tk")):
                open_scalp_chart(None, trade, bars, start, start + pd.Timedelta(seconds=n),
                                 1.0, group=legs)
                interactive = figures[-1]
                for labels in (False, True):
                    pdf = create_scalp_figure(trade, bars, start, start + pd.Timedelta(seconds=n),
                                              1.0, group=legs, include_trade_labels=labels)
                    price = pdf.axes[int(labels)]
                    volume = pdf.axes[int(labels) + 2]
                    self.assertEqual(bands(price), bands(interactive.axes[1]))
                    self.assertEqual(bands(volume), bands(interactive.axes[3]))
                    self.assertEqual(len(bands(price)), 4 if enabled else 0)
                    self.assertEqual(len(bands(volume)), 2 if enabled else 0)
                    self.assertEqual(
                        [text.get_text() for text in price.get_legend().get_texts()],
                        [text.get_text() for text in interactive.axes[1].get_legend().get_texts()],
                    )
                    self.assertEqual(pdf._suptitle.get_text(), interactive._suptitle.get_text())
                    self.assertIn("Last exit 09:20:55.456  Hold 25s", pdf._suptitle.get_text())
                    _format_pdf_times(pdf, preserve_axes=(pdf.axes[0],) if labels else ())
                    if labels:
                        _add_review_data_panel(pdf, pd.Series(dtype=str))
                    with PdfPages(BytesIO()) as output:
                        output.savefig(pdf, bbox_inches="tight")
                    FigureCanvasAgg(pdf).draw()
                    renderer = pdf.canvas.get_renderer()
                    summaries = [text for text in pdf.texts
                                 if text.get_text().startswith("Delta before entry:")]
                    self.assertEqual(len(summaries), int(enabled))
                    if summaries:
                        summary = summaries[0].get_window_extent(renderer)
                        summary_text = summaries[0].get_text().replace("\n", " ")
                        self.assertIn("Cum delta at entry: +58", summary_text)
                        for flag in ("selling absorbed (5s)", "buying absorbed (5s)",
                                     "accumulation (60s)", "distribution (60s)"):
                            self.assertIn(flag, summary_text)
                        self.assertGreater(summary.y0, pdf.axes[0].bbox.y1)
                        self.assertLess(summary.y1, pdf._suptitle.get_window_extent(renderer).y0)
                        self.assertLess(summary.x1, pdf.axes[-1].bbox.x0 if labels else pdf.bbox.x1)
                    self.assertEqual(len(pdf.axes[0].texts) if labels else 0, 3 if labels else 0)

        first_trade = trade.copy()
        first_trade["EntryDT"] = start
        with patch.object(config, "SHOW_FLOW_TEXT", True):
            pdf = create_scalp_figure(first_trade, bars, start, start + pd.Timedelta(seconds=n), 1.0)
        self.assertIn("No flow data before entry.", [text.get_text() for text in pdf.texts])
        with patch.object(config, "SHOW_FLOW_TEXT", False):
            pdf = create_scalp_figure(first_trade, bars, start, start + pd.Timedelta(seconds=n), 1.0)
        self.assertNotIn("No flow data before entry.", [text.get_text() for text in pdf.texts])

    def test_entry_volatility_uses_completed_seconds_and_prior_baseline(self):
        start = pd.Timestamp("2026-10-23 09:00:00")
        n = 16 * 60 + 2
        bars = pd.DataFrame({
            "DateTime": pd.date_range(start, periods=n, freq="s"),
            "High": [110.0] * 900 + [120.0] * 60 + [100000.0] * 2,
            "Low": 100.0,
            "Close": 100.0,
            "Ticks": 1,
        })
        entry = start + pd.Timedelta(minutes=16, milliseconds=500)
        for interval in (15, 60):
            with patch.object(config, "TRADE_REFERENCE_BAR_SEC", interval):
                self.assertEqual(_entry_volatility(bars, entry, 1.0), (20.0, 100.0))
        with patch.object(config, "TRADE_REFERENCE_BAR_SEC", 1):
            self.assertEqual(_entry_volatility(bars, entry, 1.0), (20.0, 100.0))
            self.assertEqual(_entry_volatility(bars, start + pd.Timedelta(seconds=30), 1.0),
                             (None, None))
            self.assertEqual(_entry_volatility(bars, start + pd.Timedelta(seconds=60), 1.0),
                             (10.0, None))
            self.assertEqual(_entry_volatility(bars, start + pd.Timedelta(seconds=9), 1.0),
                             (None, None))
            self.assertEqual(_entry_volatility(bars, entry, 2.0), (None, None))

            bars.loc[960:, "High"] = 200000.0
            self.assertEqual(_entry_volatility(bars, entry, 1.0), (20.0, 100.0))
            bars.loc[900:959, "High"] = 110.0
            self.assertEqual(_entry_volatility(bars, entry, 1.0), (10.0, 50.0))
            bars.loc[:4, "Ticks"] = 0
            self.assertEqual(_entry_volatility(bars, start + pd.Timedelta(seconds=10), 1.0),
                             (None, None))
            self.assertEqual(_entry_volatility(bars, entry, 1.0), (10.0, None))
            bars.loc[:4, "Ticks"] = 1
            bars = bars.drop(index=950)
            average, percentile = _entry_volatility(bars, entry, 1.0)
            self.assertAlmostEqual(average, 590 / 60)
            self.assertEqual(percentile, 0.0)

    def test_reference_interval_drives_bollinger_warmup_and_aggregation(self):
        start = pd.Timestamp("2026-10-23 09:00:00")
        n = 20 * 60 + 2
        bars = pd.DataFrame({
            "DateTime": pd.date_range(start, periods=n, freq="s"),
            "Open": np.arange(n, dtype=float),
            "High": np.arange(n, dtype=float) + 1,
            "Low": np.arange(n, dtype=float) - 1,
            "Close": np.arange(n, dtype=float),
            "Ticks": 1,
        })
        for interval in (1, 15, 60):
            with patch.object(config, "TRADE_REFERENCE_BAR_SEC", interval):
                result = _add_bollinger_bands(bars.copy())
            expected_ready = 20 * interval
            self.assertTrue(pd.isna(result["BBUpper"].iloc[expected_ready - 1]))
            self.assertTrue(np.isfinite(result["BBUpper"].iloc[expected_ready]))
            self.assertEqual(result["BBIntervalSec"].iloc[expected_ready], interval)

        with patch.object(config, "TRADE_REFERENCE_BAR_SEC", 15):
            reference = _reference_bars(bars, 15)
        self.assertEqual(reference.iloc[0]["DateTime"], start + pd.Timedelta(seconds=15))
        self.assertEqual(reference.iloc[0]["Close"], 14)
        self.assertEqual(reference.iloc[0]["High"], 15)
        self.assertEqual(reference.iloc[0]["Low"], -1)
        with patch.object(config, "TRADE_REFERENCE_BAR_SEC", 5):
            with self.assertRaisesRegex(ValueError, "must be 1, 15, or 60"):
                _add_bollinger_bands(bars.copy())

    def test_interactive_time_labels_remain_readable_when_resized(self):
        start = pd.Timestamp("2026-10-23 09:20:00")
        n = 500
        context = 900
        bars = pd.DataFrame({
            "DateTime": pd.date_range(start - pd.Timedelta(seconds=context), periods=n + context, freq="s"),
            "Open": 100.0, "High": 105.0, "Low": 95.0, "Close": 101.0,
            "Qty": 10, "Ticks": 1, "VWAP": 100.0,
            "BuyVol": 6, "SellVol": 4, "Delta": 2,
            "CumDelta": np.arange(n + context),
            "BullS": False, "BearS": False, "BullL": False, "BearL": False,
        })
        trade = pd.Series({
            "Root": "WIN", "Ativo": "WIN", "Side": "LONG",
            "EntryDT": start + pd.Timedelta(seconds=180), "EntryPrice": 100.0,
            "ExitDT": start + pd.Timedelta(seconds=240), "ExitPrice": 105.0, "PL": 20.0,
        })
        legs = pd.DataFrame([trade, trade])
        figures = []

        def canvas_for(fig, master):
            canvas = FigureCanvasAgg(fig)
            canvas.get_tk_widget = lambda: MagicMock()
            figures.append(fig)
            return canvas

        with (patch.object(config, "TRADE_REFERENCE_BAR_SEC", 1),
              patch("charting.tk.Toplevel"), patch("charting._add_nav_bar"),
              patch("charting._chart_area"), patch("charting.FigureCanvasTkAgg", side_effect=canvas_for),
              patch("charting.NavigationToolbar2Tk")):
            open_scalp_chart(None, trade, bars, start, start + pd.Timedelta(seconds=n), 1.0, group=legs)
            with patch.object(config, "SHOW_FLOW_TEXT", True):
                open_scalp_chart(None, trade, bars, start, start + pd.Timedelta(seconds=n), 1.0, group=legs)

        fig = figures[0]
        entry_label = next(text for text in fig.axes[0].texts
                           if text.get_text().startswith("ENTRY "))
        self.assertIn("Avg candle rng: 10.0 pts   15min Volty %tile: 50",
                      entry_label.get_text())
        axis = fig.axes[6]
        for size, limits in (((14, 9.5), (0, n)), ((7, 7), (0, n)), ((7, 7), (160, 260))):
            fig.set_size_inches(*size)
            axis.set_xlim(*limits)
            fig.canvas.draw()
            renderer = fig.canvas.get_renderer()
            if limits == (0, n):
                entry_box = entry_label.get_bbox_patch().get_window_extent(renderer)
                self.assertGreaterEqual(entry_box.x0, fig.bbox.x0)
                self.assertLessEqual(entry_box.x1, fig.bbox.x1)
            labels = [label for label in axis.get_xticklabels() if label.get_text()]
            self.assertGreater(len(labels), 1)
            self.assertTrue(all(label.get_rotation() == 45 for label in labels))
            boxes = [label.get_window_extent(renderer) for label in labels]
            self.assertTrue(all(not left.overlaps(right) for left, right in zip(boxes, boxes[1:])))
            self.assertTrue(all(box.y0 >= fig.bbox.y0 for box in boxes))
            self.assertTrue(all(box.x0 >= fig.bbox.x0 and box.x1 <= fig.bbox.x1 for box in boxes))
        self.assertFalse(any("Contracts:" in text.get_text()
                             for a in fig.axes for text in a.texts))
        flow_fig = figures[1]
        flow_fig.set_size_inches(7, 7)
        flow_fig.canvas.draw()
        renderer = flow_fig.canvas.get_renderer()
        boxes = [label.get_window_extent(renderer) for label in flow_fig.axes[6].get_xticklabels()
                 if label.get_text()]
        self.assertTrue(flow_fig.texts)
        for text in flow_fig.texts:
            if text.get_text().startswith("Delta before entry:"):
                self.assertTrue(all(not box.overlaps(text.get_window_extent(renderer)) for box in boxes))

    def test_flow_state_separates_confirmed_and_absorbed_flow(self):
        n = 120
        delta = [(-1) ** i * 2 for i in range(n)]
        close = [100.0] * n
        for i in range(60, 80):
            delta[i], close[i] = 30, 100 + (i - 59) * 0.5   # buying, price rising
        for i in range(90, 110):
            delta[i], close[i] = 30, close[89] if i > 90 else close[i]  # buying, price stuck
        for i in range(90, n):
            close[i] = close[79]
        bars = pd.DataFrame({"Delta": delta, "Close": close, "Open": close})
        state = _flow_state(bars, 1.0)
        self.assertEqual(state.iloc[75], 1)
        self.assertIn(state.iloc[105], (2,))

    def test_oscillators_warm_up_without_looking_ahead(self):
        closes = list(range(100, 120))
        bars = pd.DataFrame({
            "Close": closes, "High": [v + 1 for v in closes],
            "Low": [v - 1 for v in closes], "Ticks": [0, 0] + [1] * 18,
        })
        result = _scalp_oscillators(bars)
        self.assertTrue(result["RSI14"].iloc[:16].isna().all())
        self.assertEqual(result["RSI14"].iloc[16], 100)
        self.assertTrue(result["Williams14"].iloc[:15].isna().all())
        self.assertAlmostEqual(result["Williams14"].iloc[15], 100 * 14 / 15)

        bars["Close"] = bars["High"] = bars["Low"] = 100.0
        flat = _scalp_oscillators(bars)
        self.assertEqual(flat["RSI14"].iloc[-1], 50)
        self.assertTrue(flat["Williams14"].isna().all())

    def test_exit_labels_stay_outside_price_chart(self):
        start = pd.Timestamp("2026-10-23 09:20:00")
        context = 900
        total = 20 + context
        bars = pd.DataFrame({
            "DateTime": pd.date_range(start - pd.Timedelta(seconds=context), periods=total, freq="s"),
            "Open": [100.0] * total,
            "High": [105.0] * total,
            "Low": [95.0] * total,
            "Close": [101.0] * total,
            "Qty": [10] * total,
            "Ticks": [1] * total,
            "VWAP": [100.0] * total,
            "BuyVol": [6] * total,
            "SellVol": [4] * total,
            "Delta": [2] * total,
            "CumDelta": list(range(total)),
            "BullS": [False] * total,
            "BearS": [False] * total,
            "BullL": [False] * total,
            "BearL": [False] * total,
        })
        trade = pd.Series({
            "Root": "WIN", "Ativo": "WIN", "Side": "LONG",
            "EntryDT": start + pd.Timedelta(seconds=5), "EntryPrice": 100.0,
            "ExitDT": start + pd.Timedelta(seconds=6, milliseconds=389),
            "ExitPrice": 105.0, "PL": -20.0,
        })
        legs = pd.DataFrame([trade.copy() for _ in range(4)])
        other = trade.copy()
        other["ExitDT"] += pd.Timedelta(seconds=1)
        other["ExitPrice"] = 95.0
        other["PL"] = 20.0
        legs = pd.concat([legs, pd.DataFrame([other])], ignore_index=True)

        figures = []

        def canvas_for(fig, master):
            canvas = FigureCanvasAgg(fig)
            canvas.get_tk_widget = lambda: MagicMock()
            figures.append(fig)
            return canvas

        with (patch("charting.tk.Toplevel"),
              patch("charting._add_nav_bar"),
              patch("charting._chart_area"),
              patch("charting.FigureCanvasTkAgg", side_effect=canvas_for),
              patch("charting.NavigationToolbar2Tk")):
            open_scalp_chart(None, trade, bars, start, start + pd.Timedelta(seconds=20), 1.0, group=legs)
            many_legs = pd.DataFrame([trade.copy() for _ in range(12)])
            for i in range(len(many_legs)):
                many_legs.loc[i, "ExitDT"] = start + pd.Timedelta(seconds=6 + i)
                many_legs.loc[i, "ExitPrice"] = 95.0 + i
                many_legs.loc[i, "PL"] = i - 6
            open_scalp_chart(None, trade, bars, start, start + pd.Timedelta(seconds=20), 1.0, group=many_legs)

        fig = figures[0]
        entry_label = next(text for text in fig.axes[0].texts
                           if text.get_text().startswith("ENTRY "))
        self.assertIn("Avg candle rng: 10.0 pts   15min Volty %tile: N/A",
                      entry_label.get_text())
        self.assertEqual(fig.axes[6].get_ylabel(), "Flow vs price")
        pdf_fig = create_scalp_figure(
            trade, bars, start, start + pd.Timedelta(seconds=20), 1.0, group=legs
        )
        self.assertEqual(pdf_fig.axes[5].get_ylabel(), "Flow vs price")
        for price_ax in (fig.axes[1], pdf_fig.axes[0]):
            band = next(line for line in price_ax.lines
                        if line.get_label() == "Bollinger Bands (20 x 15s, 2 SD)")
            self.assertTrue(np.isfinite(band.get_ydata()).any())
            self.assertTrue(price_ax.collections)
        for chart, price_idx in ((fig, 1), (pdf_fig, 0)):
            price_ax = chart.axes[price_idx]
            oscillator = chart.axes[price_idx + 1]
            self.assertEqual(oscillator.get_ylabel(), "RSI / %R")
            self.assertEqual(chart.axes[price_idx + 2].get_ylabel(), "Aggr vol")
            self.assertEqual([line.get_label() for line in oscillator.lines[:2]],
                             ["RSI 14", "Williams %R + 100"])
            self.assertEqual([line.get_ydata()[0] for line in oscillator.lines[2:4]], [20, 80])
            self.assertEqual(oscillator.lines[0].get_ydata()[-1], 50)
            self.assertEqual(oscillator.lines[1].get_ydata()[-1], 60)
            self.assertEqual(next(line for line in price_ax.lines if line.get_label() == "Daily VWAP")
                             .get_ydata().tolist(), [100.0] * 20)
        labels, price = fig.axes[:2]
        self.assertEqual(len(labels.texts), 3)
        self.assertEqual(labels.texts[1].get_text(), "x4  09:20:06.389  105  (-80.00)")
        self.assertEqual(labels.texts[2].get_text(), "09:20:07.389  95  (+20.00)")
        connectors = [artist for artist in price.get_children() if isinstance(artist, ConnectionPatch)]
        self.assertEqual([c.xy2 for c in connectors], [(5.0, 100.0), (6.389, 105.0), (7.389, 95.0)])

        for size in ((14, 9.5), (10, 7)):
            fig.set_size_inches(*size)
            price.set_ylim(94, 106)
            fig.canvas.draw()
            renderer = fig.canvas.get_renderer()
            boxes = [text.get_bbox_patch().get_window_extent(renderer) for text in labels.texts]
            for box in boxes:
                self.assertGreater(box.y0, price.bbox.y1)
                self.assertGreaterEqual(box.x0, labels.bbox.x0)
                self.assertLessEqual(box.x1, labels.bbox.x1)
            for i, box in enumerate(boxes):
                self.assertTrue(all(not box.overlaps(other) for other in boxes[i + 1:]))
            self.assertGreater(boxes[1].x0, boxes[0].x1)
            self.assertAlmostEqual(boxes[1].y1, boxes[2].y1, delta=1)
            self.assertEqual(entry_label.get_fontweight(), "bold")

        reviewed_fig = create_scalp_figure(
            trade, bars, start, start + pd.Timedelta(seconds=20), 1.0,
            group=legs, include_trade_labels=True,
        )
        _format_pdf_times(reviewed_fig, preserve_axes=(reviewed_fig.axes[0],))
        _add_review_data_panel(reviewed_fig, pd.Series({
            "process_grade": "Good", "setup": "Buy support",
            "mistake_tag": "Chasing", "notes": "Review text",
        }))
        with PdfPages(BytesIO()) as pdf:
            pdf.savefig(reviewed_fig, bbox_inches="tight")
        FigureCanvasAgg(reviewed_fig).draw()
        renderer = reviewed_fig.canvas.get_renderer()
        labels, price = reviewed_fig.axes[:2]
        self.assertEqual(len(labels.texts), 3)
        self.assertIn("Avg candle rng:", labels.texts[0].get_text())
        self.assertEqual(len([artist for artist in price.get_children()
                              if isinstance(artist, ConnectionPatch)]), 3)
        for label in labels.texts:
            box = label.get_bbox_patch().get_window_extent(renderer)
            self.assertGreater(box.y0, price.bbox.y1)
            self.assertGreaterEqual(box.x0, labels.bbox.x0)
            self.assertLessEqual(box.x1, labels.bbox.x1)
        panel = reviewed_fig.axes[-1]
        for text in panel.texts:
            box = text.get_window_extent(renderer)
            self.assertGreaterEqual(box.x0, panel.bbox.x0)
            self.assertLessEqual(box.x1, panel.bbox.x1)
            self.assertGreaterEqual(box.y0, panel.bbox.y0)
            self.assertLessEqual(box.y1, panel.bbox.y1)

        many_reviewed = create_scalp_figure(
            trade, bars, start, start + pd.Timedelta(seconds=20), 1.0,
            group=many_legs, include_trade_labels=True,
        )
        _format_pdf_times(many_reviewed, preserve_axes=(many_reviewed.axes[0],))
        _add_review_data_panel(many_reviewed, pd.Series(dtype=str))
        FigureCanvasAgg(many_reviewed).draw()
        renderer = many_reviewed.canvas.get_renderer()
        labels, price = many_reviewed.axes[:2]
        boxes = [text.get_bbox_patch().get_window_extent(renderer) for text in labels.texts]
        self.assertEqual(len(boxes), 13)
        for i, box in enumerate(boxes):
            self.assertGreater(box.y0, price.bbox.y1)
            self.assertGreaterEqual(box.x0, labels.bbox.x0)
            self.assertLessEqual(box.x1, labels.bbox.x1)
            self.assertTrue(all(not box.overlaps(other) for other in boxes[i + 1:]))

        many_fig = figures[1]
        many_labels, many_price = many_fig.axes[:2]
        self.assertEqual(len(many_labels.texts), 13)
        many_connectors = [artist for artist in many_price.get_children()
                           if isinstance(artist, ConnectionPatch)]
        self.assertEqual([c.xy2 for c in many_connectors],
                         [(5.0, 100.0)] + [(float(6 + i), 95.0 + i) for i in range(12)])
        for size in ((14, 9.5), (10, 7), (7, 7)):
            many_fig.set_size_inches(*size)
            many_fig.canvas.draw()
            renderer = many_fig.canvas.get_renderer()
            boxes = [text.get_bbox_patch().get_window_extent(renderer) for text in many_labels.texts]
            for box in boxes:
                self.assertGreaterEqual(box.x0, many_labels.bbox.x0)
                self.assertLessEqual(box.x1, many_labels.bbox.x1)
                self.assertGreaterEqual(box.y0, many_labels.bbox.y0)
                self.assertLessEqual(box.y1, many_labels.bbox.y1)
                self.assertGreater(box.y0, many_price.bbox.y1)
            for i, box in enumerate(boxes):
                self.assertTrue(all(not box.overlaps(other) for other in boxes[i + 1:]))
            self.assertTrue(all(box.x0 > boxes[0].x1 for box in boxes[1:]))
            self.assertGreater(len({round(box.y1) for box in boxes[1:]}), 1)
            for box, connector in zip(boxes, many_connectors):
                x, y = many_labels.transAxes.transform(connector.xy1)
                self.assertAlmostEqual(x, (box.x0 + box.x1) / 2, delta=1)
                self.assertAlmostEqual(y, box.y0, delta=1)


if __name__ == "__main__":
    unittest.main()

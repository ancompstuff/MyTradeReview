import unittest
from unittest.mock import MagicMock, patch

import pandas as pd
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.patches import ConnectionPatch

from charting import create_scalp_figure, open_scalp_chart


class ScalpExitLabelTests(unittest.TestCase):
    def test_exit_labels_stay_outside_price_chart(self):
        start = pd.Timestamp("2026-10-23 09:20:00")
        bars = pd.DataFrame({
            "DateTime": pd.date_range(start, periods=20, freq="s"),
            "Open": [100.0] * 20,
            "High": [105.0] * 20,
            "Low": [95.0] * 20,
            "Close": [101.0] * 20,
            "Qty": [10] * 20,
            "BuyVol": [6] * 20,
            "SellVol": [4] * 20,
            "Delta": [2] * 20,
            "CumDelta": list(range(20)),
            "BullS": [False] * 20,
            "BearS": [False] * 20,
            "BullL": [False] * 20,
            "BearL": [False] * 20,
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

        fig = figures[0]
        self.assertEqual(fig.axes[5].get_ylabel(), "Effort - Result")
        pdf_fig = create_scalp_figure(
            trade, bars, start, start + pd.Timedelta(seconds=20), 1.0, group=legs
        )
        self.assertEqual(pdf_fig.axes[4].get_ylabel(), "Effort - Result")
        labels, price = fig.axes[:2]
        self.assertEqual(len(labels.texts), 2)
        self.assertEqual(labels.texts[0].get_text(), "x4  09:20:06.389  105  (-80.00)")
        self.assertEqual(labels.texts[1].get_text(), "09:20:07.389  95  (+20.00)")
        connectors = [artist for artist in price.get_children() if isinstance(artist, ConnectionPatch)]
        self.assertEqual([c.xy2 for c in connectors], [(6.389, 105.0), (7.389, 95.0)])

        for size in ((14, 9.5), (10, 7)):
            fig.set_size_inches(*size)
            price.set_ylim(94, 106)
            fig.canvas.draw()
            renderer = fig.canvas.get_renderer()
            for text in labels.texts:
                self.assertGreater(text.get_bbox_patch().get_window_extent(renderer).y0, price.bbox.y1)
                self.assertTrue(text.get_clip_on())
                self.assertTrue(text.get_bbox_patch().get_clip_on())


if __name__ == "__main__":
    unittest.main()

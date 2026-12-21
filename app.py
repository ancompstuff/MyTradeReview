"""Main Tkinter application for loading trades, filtering results, reviewing process, and opening charts."""

from __future__ import annotations

import smtplib
import warnings

warnings.filterwarnings(
    "ignore",
    message=r".*Pyarrow will become a required dependency of pandas.*",
    category=DeprecationWarning,
)
warnings.filterwarnings(
    "ignore",
    message=r".*ChainedAssignmentError: behaviour will change in pandas 3\.0!.*",
    category=FutureWarning,
)

import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from datetime import datetime
from pathlib import Path

import pandas as pd

import config
from data_loader import load_all, load_15min_markets, add_market_indicators, aggregate_trade_entries
from charting import open_trade_chart, open_day_chart, open_scalp_chart, open_market_chart
from reviews import load_reviews, save_review, merge_reviews, review_id
from stats import make_stats_report
from file_picker import ask_for_files
import tick_loader


def _ms(ts) -> str:
    ts = pd.Timestamp(ts)
    return f"{ts:%H:%M:%S}.{ts.microsecond // 1000:03d}"


class TradeReviewApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("My Trade Review - 2026")
        self.geometry("1600x900")
        self.minsize(1150, 700)

        self.trades = pd.DataFrame()
        self.markets = {}
        self.markets_15min = {}
        self.reviews = pd.DataFrame()
        self.view_df = pd.DataFrame()
        self.selected_trade_id = None
        self.current_market_choice = None
        self.current_trades_file = None
        self.current_market_file = None
        self.tick_parquet = None
        self.reviews_file = config.REVIEWS_FILE

        self._build_ui()
        self.after(100, self.load_data)

    def _build_ui(self):
        top = ttk.Frame(self, padding=8)
        top.pack(fill=tk.X)

        self.summary_var = tk.StringVar(value="Loading data...")
        ttk.Label(top, textvariable=self.summary_var, font=("Segoe UI", 10, "bold")).pack(side=tk.LEFT, padx=(0, 20))
        ttk.Button(top, text="Reload files", command=self.load_data).pack(side=tk.RIGHT, padx=3)
        ttk.Button(top, text="Show stats", command=self.show_stats).pack(side=tk.RIGHT, padx=3)
        ttk.Button(top, text="Open selected chart", command=self.open_selected_chart).pack(side=tk.RIGHT, padx=3)
        ttk.Button(top, text="Open day chart", command=self.open_day_chart).pack(side=tk.RIGHT, padx=3)
        ttk.Button(top, text="Export reviewed charts", command=self.export_reviewed_charts).pack(side=tk.RIGHT, padx=3)
        ttk.Button(top, text="Export day PDF", command=self.export_day_pdf).pack(side=tk.RIGHT, padx=3)

        filters = ttk.Frame(self, padding=(8, 2, 8, 8))
        filters.pack(fill=tk.X)
        ttk.Button(filters, text="Print Dollar", command=lambda: self.open_15min_chart("DOLLAR")).pack(side=tk.RIGHT, padx=3)
        ttk.Button(filters, text="Print winfut", command=lambda: self.open_15min_chart("WIN")).pack(side=tk.RIGHT, padx=3)

        ttk.Label(filters, text="Trade source:").pack(side=tk.LEFT)
        self.trade_source_var = tk.StringVar(value="")
        self.trade_source_combo = ttk.Combobox(
            filters, textvariable=self.trade_source_var, values=[], width=12, state="readonly"
        )
        self.trade_source_combo.pack(side=tk.LEFT, padx=(4, 14))
        self.trade_source_combo.bind("<<ComboboxSelected>>", self.on_trade_source_change)

        ttk.Label(filters, text="Instrument:").pack(side=tk.LEFT)
        self.instrument_var = tk.StringVar(value="All")
        self.instrument_combo = ttk.Combobox(filters, textvariable=self.instrument_var, values=["All"], width=12, state="readonly")
        self.instrument_combo.pack(side=tk.LEFT, padx=(4, 14))
        self.instrument_combo.bind("<<ComboboxSelected>>", lambda e: self.apply_filters())

        ttk.Label(filters, text="Outcome:").pack(side=tk.LEFT)
        self.outcome_var = tk.StringVar(value="All")
        out = ttk.Combobox(filters, textvariable=self.outcome_var, values=["All", "Win", "Loss", "Flat"], width=8, state="readonly")
        out.pack(side=tk.LEFT, padx=(4, 14))
        out.bind("<<ComboboxSelected>>", lambda e: self.apply_filters())

        ttk.Label(filters, text="Review:").pack(side=tk.LEFT)
        self.review_filter_var = tk.StringVar(value="All")
        rev = ttk.Combobox(filters, textvariable=self.review_filter_var,
                           values=["All", "Unreviewed", "Reviewed"], width=11, state="readonly")
        rev.pack(side=tk.LEFT, padx=(4, 14))
        rev.bind("<<ComboboxSelected>>", lambda e: self.apply_filters())

        ttk.Label(filters, text="Day:").pack(side=tk.LEFT)
        self.day_var = tk.StringVar(value="")
        self.day_combo = ttk.Combobox(filters, textvariable=self.day_var, values=[], width=12, state="readonly")
        self.day_combo.pack(side=tk.LEFT, padx=(4, 14))

        ttk.Label(filters, text="Tip: single-click to select/review; double-click opens grouped chart.").pack(side=tk.LEFT, padx=15)

        table_frame = ttk.Frame(self, padding=(8, 0, 8, 5))
        table_frame.pack(fill=tk.BOTH, expand=True)

        columns = [
            "Date", "EntryTime", "ExitTime", "Instrument", "Side", "Qty", "Leg",
            "Entry", "Exit", "Duration", "PL", "DayPL", "NoDay", "Gap", "Process", "Tag"
        ]
        self.tree = ttk.Treeview(table_frame, columns=columns, show="headings", selectmode="browse")

        widths = {
            "Date": 90, "EntryTime": 110, "ExitTime": 110, "Instrument": 90, "Side": 65,
            "Qty": 40, "Leg": 55, "Entry": 85, "Exit": 85, "Duration": 78, "PL": 80,
            "DayPL": 90, "NoDay": 60, "Gap": 78, "Process": 120, "Tag": 180,
        }
        headings = {
            "Date": "Date", "EntryTime": "Entry time", "ExitTime": "Exit time", "Instrument": "Contract",
            "Side": "Side", "Qty": "Qty", "Leg": "Leg", "Entry": "Entry", "Exit": "Exit",
            "Duration": "Hold", "PL": "P/L R$", "DayPL": "Day P/L after", "NoDay": "Trade #",
            "Gap": "Gap prev", "Process": "Process", "Tag": "Primary tag",
        }
        for c in columns:
            self.tree.heading(c, text=headings[c], command=lambda col=c: self.sort_tree(col, False))
            self.tree.column(c, width=widths[c], anchor=tk.CENTER if c not in ("Process", "Tag") else tk.W)

        yscroll = ttk.Scrollbar(table_frame, orient=tk.VERTICAL, command=self.tree.yview)
        xscroll = ttk.Scrollbar(table_frame, orient=tk.HORIZONTAL, command=self.tree.xview)
        self.tree.configure(yscrollcommand=yscroll.set, xscrollcommand=xscroll.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        yscroll.grid(row=0, column=1, sticky="ns")
        xscroll.grid(row=1, column=0, sticky="ew")
        table_frame.rowconfigure(0, weight=1)
        table_frame.columnconfigure(0, weight=1)

        # Alternate shade per entry group + win/loss color
        self.tree.tag_configure("Win0", background="#eef9ee")
        self.tree.tag_configure("Win1", background="#d8f0d8")
        self.tree.tag_configure("Loss0", background="#fff0f0")
        self.tree.tag_configure("Loss1", background="#f8dddd")
        self.tree.tag_configure("Flat0", background="#f7f7f7")
        self.tree.tag_configure("Flat1", background="#ececec")

        self.tree.bind("<<TreeviewSelect>>", self.on_select_trade)
        self.tree.bind("<Double-1>", lambda e: self.open_selected_chart())

        review = ttk.LabelFrame(self, text="Process review for selected trade", padding=8)
        review.pack(fill=tk.X, padx=8, pady=(0, 8))

        ttk.Label(review, text="Grade:").grid(row=0, column=0, sticky="w")
        self.grade_var = tk.StringVar(value="Unreviewed")
        ttk.Combobox(review, textvariable=self.grade_var, values=config.PROCESS_GRADES, state="readonly", width=22).grid(row=0, column=1, sticky="w", padx=(4, 14))

        ttk.Label(review, text="Setup:").grid(row=0, column=2, sticky="w")
        self.setup_var = tk.StringVar()
        ttk.Combobox(review, textvariable=self.setup_var, values=config.SETUPS, width=24).grid(row=0, column=3, sticky="ew", padx=(4, 14))

        ttk.Label(review, text="Primary tag:").grid(row=0, column=4, sticky="w")
        self.tag_var = tk.StringVar()
        ttk.Combobox(review, textvariable=self.tag_var, values=config.MISTAKE_TAGS, width=29, state="readonly").grid(row=0, column=5, sticky="w", padx=(4, 14))

        ttk.Button(review, text="Save review", command=self.save_current_review).grid(row=0, column=6, padx=4)

        ttk.Label(review, text="Notes:").grid(row=1, column=0, sticky="nw", pady=(8, 0))
        self.notes = tk.Text(review, height=3, wrap="word", font=("Segoe UI", 9))
        self.notes.grid(row=1, column=1, columnspan=6, sticky="ew", padx=(4, 0), pady=(8, 0))
        review.columnconfigure(3, weight=1)

        self.status_var = tk.StringVar(value="")
        ttk.Label(self, textvariable=self.status_var, relief=tk.SUNKEN, anchor=tk.W).pack(fill=tk.X, side=tk.BOTTOM)

    def _refresh_instrument_filter_values(self):
        roots = sorted(self.trades["Root"].dropna().astype(str).unique().tolist()) if not self.trades.empty else []
        values = ["All"] + roots
        self.instrument_combo.configure(values=values)
        if self.instrument_var.get() not in values:
            self.instrument_var.set("All")

    def load_data(self):
        choice = ask_for_files(self)
        if choice is None:
            self.status_var.set("Load cancelled.")
            return

        trades_file, market_choice, data_file, source, reviews_file, files_15 = choice
        try:
            tick_parquet = None
            market_df = None

            if source == "tick":
                self.status_var.set("Preparing tick file (first time may take a while)...")
                self.update_idletasks()
                tick_parquet = tick_loader.ensure_parquet(data_file)

                self.status_var.set("Building 1-minute bars from tick file...")
                self.update_idletasks()
                minute_df = tick_loader.minute_bars(tick_parquet)
                market_df = add_market_indicators(minute_df, config.MA_FAST, config.MA_SLOW)

            self.status_var.set("Reading trades...")
            self.update_idletasks()

            with warnings.catch_warnings(record=True) as import_warnings:
                warnings.simplefilter("always", UserWarning)
                trades, markets = load_all(
                    trades_file=trades_file,
                    market_choice=market_choice,
                    market_file=None if source == "tick" else data_file,
                    fast_ma=config.MA_FAST,
                    slow_ma=config.MA_SLOW,
                    market_df=market_df,
                )

            markets_15min = load_15min_markets(files_15, config.MA_FAST, config.MA_SLOW)
            reviews = load_reviews(reviews_file)
            reviewed_trades = merge_reviews(trades, reviews)
            self.markets = markets
            self.markets_15min = markets_15min
            self.tick_parquet = tick_parquet
            self.reviews_file = reviews_file
            self.reviews = reviews
            self.trades = reviewed_trades

            sources = sorted(self.trades["Source"].unique().tolist())
            self.trade_source_combo.configure(values=sources)
            if self.trade_source_var.get() not in sources:
                self.trade_source_var.set(sources[0])
            self._refresh_instrument_filter_values()
            self.on_trade_source_change()

            root = next(iter(markets.keys()))
            n_positions = len(aggregate_trade_entries(self.trades))
            self.status_var.set(
                f"Loaded {len(self.trades)} legs ({n_positions} entries) across {len(sources)} trade source(s) | "
                f"{market_choice} bars: {len(markets[root]):,} | "
                f"Market data: {'Tick CSV' if source == 'tick' else '1-minute CSV'}"
            )
            if import_warnings:
                messagebox.showwarning(
                    "Trade import warnings",
                    "\n\n".join(str(w.message) for w in import_warnings),
                    parent=self,
                )
        except Exception as exc:
            messagebox.showerror("Could not load files", str(exc))
            self.status_var.set("Load failed.")

    def _source_trades(self):
        if self.trades.empty:
            return self.trades.copy()
        return self.trades[self.trades["Source"] == self.trade_source_var.get()].copy()

    def on_trade_source_change(self, _event=None):
        self.selected_trade_id = None
        self.grade_var.set("Unreviewed")
        self.setup_var.set("")
        self.tag_var.set("")
        self.notes.delete("1.0", tk.END)
        self.apply_filters()
        self.update_summary()

    def update_summary(self):
        df = aggregate_trade_entries(self._source_trades())
        if df.empty:
            self.summary_var.set("No trades loaded")
            return
        wins = (df.PL > 0).sum()
        losses = (df.PL < 0).sum()
        avg_win = df.loc[df.PL > 0, "PL"].mean()
        avg_loss = df.loc[df.PL < 0, "PL"].mean()
        gross_win = df.loc[df.PL > 0, "PL"].sum()
        gross_loss = -df.loc[df.PL < 0, "PL"].sum()
        pf = gross_win / gross_loss if gross_loss > 0 else float("nan")
        self.summary_var.set(
            f"{self.trade_source_var.get()} | {len(df)} trades | Net R$ {df.PL.sum():.2f} | Win rate {wins/len(df):.1%} | "
            f"Avg win R$ {avg_win:.2f} | Avg loss R$ {avg_loss:.2f} | PF {pf:.2f} | {df.Date.nunique()} trading days"
        )

    def apply_filters(self):
        if self.trades.empty:
            self.view_df = self.trades.copy()
            self.populate_tree()
            return
        df = self._source_trades()
        if self.instrument_var.get() != "All":
            df = df[df.Root == self.instrument_var.get()]
        entries = aggregate_trade_entries(df)
        if self.outcome_var.get() != "All":
            outcome = self.outcome_var.get()
            entries = entries[
                (entries.PL > 0) if outcome == "Win" else
                (entries.PL < 0) if outcome == "Loss" else
                entries.PL.eq(0)
            ]
        rf = self.review_filter_var.get()
        if rf == "Unreviewed":
            entries = entries[entries.process_grade.eq("Unreviewed")]
        elif rf == "Reviewed":
            entries = entries[~entries.process_grade.eq("Unreviewed")]
        df = df[df.PositionId.isin(entries.PositionId)]
        self.view_df = df.copy()
        self.populate_tree()

    def populate_tree(self):
        self.tree.delete(*self.tree.get_children())
        for _, r in self.view_df.iterrows():
            if r.Root == "WIN":
                entry_fmt = f"{r.EntryPrice:,.0f}"
                exit_fmt = f"{r.ExitPrice:,.0f}"
            else:
                entry_fmt = f"{r.EntryPrice:,.2f}"
                exit_fmt = f"{r.ExitPrice:,.2f}"

            pos_qty = int(r.PositionQty) if pd.notna(r.get("PositionQty")) else int(r.Qty)
            leg_text = f"{int(r.LegNo)}/{pos_qty}" if pos_qty > 1 else ""
            shade = int(r.GroupNo) % 2
            process_short = r.process_grade.replace(" - ", " ")

            vals = (
                r.EntryDT.strftime("%d/%m/%Y"),
                _ms(r.EntryDT),
                _ms(r.ExitDT),
                r.Ativo,
                r.Side,
                f"{r.Qty:.0f}",
                leg_text,
                entry_fmt,
                exit_fmt,
                r.Duration,
                f"{r.PL:.2f}",
                f"{r.DayPLAfter:.2f}",
                f"{int(r.TradeNoDay)}/{int(r.TradesDay)}",
                r.GapPrev,
                process_short,
                r.mistake_tag,
            )
            self.tree.insert("", tk.END, iid=r.trade_id, values=vals, tags=(f"{r.Outcome}{shade}",))
        self._refresh_day_values()

    def selected_trade(self):
        sel = self.tree.selection()
        if not sel:
            return None
        tid = sel[0]
        rows = self.trades[self.trades.trade_id == tid]
        return None if rows.empty else rows.iloc[0]

    def on_select_trade(self, _event=None):
        trade = self.selected_trade()
        if trade is None:
            return
        self.selected_trade_id = trade.trade_id
        self.grade_var.set(trade.process_grade or "Unreviewed")
        self.setup_var.set(trade.setup or "")
        self.tag_var.set(trade.mistake_tag or "")
        self.notes.delete("1.0", tk.END)
        self.notes.insert("1.0", trade.notes or "")
        self.status_var.set(
            f"Selected {trade.Ativo} {trade.EntryDT:%d/%m/%Y} {_ms(trade.EntryDT)} | {trade.Side} | P/L R$ {trade.PL:.2f}"
        )
        self.day_var.set(trade.EntryDT.strftime("%d/%m/%Y"))

    def _group_for(self, trade):
        if "PositionId" not in self.trades.columns:
            return self.trades[self.trades.trade_id == trade.trade_id].copy()
        pid = trade.get("PositionId")
        if pd.isna(pid):
            return self.trades[self.trades.trade_id == trade.trade_id].copy()
        same = self._source_trades()
        same = same[same["PositionId"] == pid].copy()
        return same.sort_values("ExitDT").reset_index(drop=True)

    def _add_chart_review_panel(self, win, body, trade):
        reviews_file = self.reviews_file
        sidebar = ttk.Frame(body, padding=(4, 4))
        sidebar.pack(side=tk.RIGHT, fill=tk.Y)
        toggle = ttk.Button(sidebar, text="Hide review")
        toggle.pack(fill=tk.X)
        panel = ttk.LabelFrame(sidebar, text="Entry review", padding=8)
        panel.pack(fill=tk.BOTH, expand=True, pady=(6, 0))

        grade = tk.StringVar(value=trade.process_grade or "Unreviewed")
        setup = tk.StringVar(value=trade.setup or "")
        tag = tk.StringVar(value=trade.mistake_tag or "")
        for label, variable, values in (
            ("Grade", grade, config.PROCESS_GRADES),
            ("Setup", setup, config.SETUPS),
            ("Primary tag", tag, config.MISTAKE_TAGS),
        ):
            ttk.Label(panel, text=label).pack(anchor=tk.W, pady=(5, 0))
            widget = ttk.Combobox(panel, textvariable=variable, values=values,
                                  state="normal" if label == "Setup" else "readonly", width=22)
            widget.pack(fill=tk.X)

        ttk.Label(panel, text="Notes").pack(anchor=tk.W, pady=(8, 0))
        notes = tk.Text(panel, width=24, height=12, wrap="word")
        notes.pack(fill=tk.BOTH, expand=True)
        notes.insert("1.0", trade.notes or "")
        current = [grade.get(), setup.get(), tag.get(), trade.notes or ""]

        def save():
            if self.reviews_file != reviews_file or not self.trades.trade_id.eq(trade.trade_id).any():
                messagebox.showerror(
                    "Could not save review",
                    "The loaded trades or reviews file changed. Close this chart and open the trade again.",
                    parent=win,
                )
                return False
            saved = self._save_trade_review(
                trade, grade.get(), setup.get(), tag.get(),
                notes.get("1.0", "end-1c"), parent=win,
            )
            if saved is not None:
                notes.delete("1.0", tk.END)
                notes.insert("1.0", saved["notes"])
                current[:] = [grade.get(), setup.get(), tag.get(), saved["notes"]]
                return True
            return False

        ttk.Button(panel, text="Save review", command=save).pack(fill=tk.X, pady=(8, 0))

        def toggle_panel():
            if panel.winfo_manager():
                panel.pack_forget()
                toggle.configure(text="Show review")
            else:
                panel.pack(fill=tk.BOTH, expand=True, pady=(6, 0))
                toggle.configure(text="Hide review")

        toggle.configure(command=toggle_panel)

        def has_changes():
            return ([grade.get(), setup.get(), tag.get()] != current[:3]
                    or notes.get("1.0", "end-1c") != current[3])

        win.save_pending_review = lambda: not has_changes() or save()
        win.protocol("WM_DELETE_WINDOW", lambda: win.destroy() if win.save_pending_review() else None)

    def _chart_trade_ids_in_current_order(self):
        return list(self.tree.get_children(""))

    def _navigate_chart(self, current_trade_id, direction, chart_window, original_ids=None):
        visible_ids = self._chart_trade_ids_in_current_order()
        ids = visible_ids if current_trade_id in visible_ids else (original_ids or visible_ids)
        if current_trade_id not in ids:
            return

        pos_by_id = self.trades.set_index("trade_id")["PositionId"].to_dict() if "PositionId" in self.trades.columns else {}
        cur_pid = pos_by_id.get(current_trade_id)

        idx = ids.index(current_trade_id) + direction
        while 0 <= idx < len(ids):
            if ids[idx] in visible_ids and (cur_pid is None or pos_by_id.get(ids[idx]) != cur_pid):
                break
            idx += direction
        if idx < 0 or idx >= len(ids):
            return

        if chart_window is not None and not chart_window.save_pending_review():
            return
        next_id = ids[idx]
        self.tree.selection_set(next_id)
        self.tree.focus(next_id)
        self.tree.see(next_id)
        self.on_select_trade()

        if chart_window is not None and chart_window.winfo_exists():
            chart_window.destroy()
        self.open_selected_chart()

    def open_selected_chart(self):
        trade = self.selected_trade()
        if trade is None:
            messagebox.showinfo("Select a trade", "Select a trade in the table first.")
            return

        group = self._group_for(trade)
        group_df = group if len(group) > 1 else None
        last_exit = group["ExitDT"].max()
        group_duration = max((last_exit - trade.EntryDT).total_seconds(), 0.0)

        ids = self._chart_trade_ids_in_current_order()
        pos_by_id = self.trades.set_index("trade_id")["PositionId"].to_dict() if "PositionId" in self.trades.columns else {}
        cur_pid = pos_by_id.get(trade.trade_id)
        pos = ids.index(trade.trade_id) if trade.trade_id in ids else 0

        def _has(direction):
            i = pos + direction
            while 0 <= i < len(ids) and cur_pid is not None and pos_by_id.get(ids[i]) == cur_pid:
                i += direction
            return 0 <= i < len(ids)

        has_prev, has_next = _has(-1), _has(+1)
        n_entries = len({pos_by_id.get(i, i) for i in ids}) if pos_by_id else len(ids)
        entry_no = len({pos_by_id.get(i, i) for i in ids[:pos + 1]}) if pos_by_id else pos + 1
        position_text = f"Entry {entry_no} of {n_entries} in current list"
        if group_df is not None:
            position_text += f"   ({len(group_df)} contracts)"

        prev_cb = lambda w: self._navigate_chart(trade.trade_id, -1, w, ids)
        next_cb = lambda w: self._navigate_chart(trade.trade_id, +1, w, ids)
        review_panel = lambda win, body: self._add_chart_review_panel(win, body, trade)

        if self.tick_parquet is not None and group_duration <= config.SCALP_AUTO_MAX_SEC:
            try:
                tick_size = config.TICK_SIZE.get(trade.Root, 0.01)
                span_trade = trade.copy()
                span_trade["ExitDT"] = last_exit
                bars, v0, v1 = tick_loader.prepare_scalp_bars(self.tick_parquet, span_trade, tick_size)
                open_scalp_chart(
                    self, trade, bars, v0, v1, tick_size,
                    on_previous=prev_cb, on_next=next_cb,
                    has_previous=has_prev, has_next=has_next,
                    position_text=position_text, group=group_df, review_panel=review_panel,
                )
                return
            except Exception as exc:
                messagebox.showerror("Scalp chart error", str(exc))
                return

        market = self.markets.get(trade.Root)
        if market is None:
            messagebox.showerror("No data", f"No market data loaded for {trade.Root}.")
            return

        open_trade_chart(
            self, market, trade,
            on_previous=prev_cb, on_next=next_cb,
            has_previous=has_prev, has_next=has_next,
            position_text=position_text,
            trade_group=group_df,
            review_panel=review_panel,
        )

    def _day_values(self):
        df = self._source_trades()
        if df.empty:
            return []
        return [d.strftime("%d/%m/%Y") for d in sorted(df["Date"].unique())]

    def _refresh_day_values(self):
        values = self._day_values()
        self.day_combo.configure(values=values)
        if not values:
            self.day_var.set("")
        elif self.day_var.get() not in values:
            self.day_var.set(values[-1])

    def export_day_pdf(self):
        self._export_day_pdf(include_review_data=False)

    def export_reviewed_charts(self):
        self._export_day_pdf(include_review_data=True)

    def _export_day_pdf(self, *, include_review_data):
        day_text = self.day_var.get()
        values = self._day_values()
        if not day_text or day_text not in values:
            messagebox.showinfo("Select a day", "Choose a day in the Day dropdown first.")
            return

        if include_review_data:
            for chart in self.winfo_children():
                save_pending_review = vars(chart).get("save_pending_review")
                if save_pending_review is not None and not save_pending_review():
                    return

        session_date = datetime.strptime(day_text, "%d/%m/%Y").date()
        report_name = "Reviewed Charts" if include_review_data else "Daily Review"
        default_name = f"{session_date:%Y-%m-%d} - {self.trade_source_var.get()} {report_name}.pdf"
        from file_picker import _load_last, _save_last
        last = _load_last()
        last_pdf_dir = last.get("pdf_output_dir", str(config.OUTPUT_DIR))
        pdf_path = filedialog.asksaveasfilename(
            parent=self,
            title=f"Save {report_name.lower()} PDF",
            initialdir=last_pdf_dir,
            initialfile=default_name,
            defaultextension=".pdf",
            filetypes=[("PDF files", "*.pdf")],
        )
        if not pdf_path:
            return
        chosen_dir = str(Path(pdf_path).resolve().parent)
        try:
            _save_last({"pdf_output_dir": chosen_dir})
        except OSError as exc:
            messagebox.showwarning(
                "Could not save settings", f"The PDF folder will not be remembered:\n{exc}", parent=self
            )

        source_trades = self._source_trades()
        day_trades = source_trades[source_trades["Date"] == session_date].copy()
        if day_trades.empty:
            messagebox.showinfo("No trades", f"No trades on {day_text}.")
            return

        try:
            from pdf_export import generate_daily_trade_pdf

            result, problems = generate_daily_trade_pdf(
                day_trades,
                self.markets,
                pdf_path,
                tick_parquet=self.tick_parquet,
                status_callback=lambda message: self.status_var.set(message),
                markets_15min=self.markets_15min,
                include_review_data=include_review_data,
            )
            from pdf_email import send_pdf_email

            try:
                send_pdf_email(result, report_name)
            except (OSError, RuntimeError, smtplib.SMTPException) as exc:
                messagebox.showwarning(
                    "PDF saved; email not sent",
                    f"Saved: {result}\n\nCould not email the PDF to "
                    f"andystradingstuff@gmail.com:\n{exc}",
                    parent=self,
                )
                self.status_var.set("PDF created; email failed.")
                return
            if problems:
                messagebox.showwarning(
                    "PDF created with warnings",
                    f"Saved and emailed to andystradingstuff@gmail.com: {result}\n\n"
                    f"{len(problems)} issue(s):\n" + "\n".join(problems[:10]),
                    parent=self,
                )
            else:
                messagebox.showinfo(
                    "PDF created and emailed",
                    f"Saved: {result}\n\nEmailed to andystradingstuff@gmail.com.",
                    parent=self,
                )
        except Exception as exc:
            messagebox.showerror("Could not create PDF", str(exc))
            self.status_var.set("PDF export failed.")

    def open_15min_chart(self, instrument):
        label = "Dollar" if instrument == "DOLLAR" else "WINFUT"
        open_market_chart(self, self.markets_15min.get(instrument), label)

    def open_day_chart(self, day_text=None):
        values = self._day_values()
        day_text = day_text or self.day_var.get()
        if not day_text or day_text not in values:
            messagebox.showinfo("Select a day", "Choose a day in the Day dropdown first.")
            return

        session_date = datetime.strptime(day_text, "%d/%m/%Y").date()
        day_trades = self.view_df[self.view_df["Date"] == session_date]
        if day_trades.empty:
            messagebox.showinfo("No trades", f"No trades on {day_text}.")
            return

        root = day_trades.iloc[0]["Root"]
        market = self.markets.get(root)
        if market is None:
            messagebox.showerror("No data", f"No market data loaded for {root}.")
            return

        pos = values.index(day_text)
        open_day_chart(
            self, market, day_trades, session_date,
            on_previous=lambda w: self._navigate_day(day_text, -1, w),
            on_next=lambda w: self._navigate_day(day_text, +1, w),
            has_previous=pos > 0,
            has_next=pos < len(values) - 1,
            position_text=f"Day {pos + 1} of {len(values)}  ({day_text})",
        )

    def _navigate_day(self, current_text, direction, chart_window):
        values = self._day_values()
        if current_text not in values:
            return
        target = values.index(current_text) + direction
        if target < 0 or target >= len(values):
            return
        if chart_window is not None and chart_window.winfo_exists():
            chart_window.destroy()
        self.day_var.set(values[target])
        self.open_day_chart(values[target])

    def save_current_review(self):
        trade = self.selected_trade()
        if trade is None:
            messagebox.showinfo("Select a trade", "Select a trade before saving a review.")
            return
        self._save_trade_review(
            trade, self.grade_var.get(), self.setup_var.get(), self.tag_var.get(),
            self.notes.get("1.0", "end-1c"), parent=self,
        )

    def _save_trade_review(self, trade, grade, setup, tag, notes, *, parent):
        base_cols = [c for c in self.trades.columns if c not in ["process_grade", "setup", "mistake_tag", "notes", "updated_at"]]
        base = self.trades[base_cols].copy()
        try:
            save_review(self.reviews_file, review_id(trade), grade, setup, tag, notes)
            self.reviews = load_reviews(self.reviews_file)
        except (OSError, UnicodeError, pd.errors.ParserError, ValueError) as exc:
            messagebox.showerror("Could not save review", str(exc), parent=parent)
            return None

        selection = self.tree.selection()
        self.trades = merge_reviews(base, self.reviews)
        self.apply_filters()
        if selection and selection[0] in self.tree.get_children():
            self.tree.selection_set(selection[0])
            self.tree.see(selection[0])
            self.on_select_trade()
        self.status_var.set("Review saved.")
        return self.trades.loc[self.trades.trade_id == trade.trade_id].iloc[0]

    def sort_tree(self, col, reverse):
        items = [(self.tree.set(k, col), k) for k in self.tree.get_children("")]

        def key(item):
            value = item[0]
            try:
                return (0, float(value.replace(",", "")))
            except Exception:
                return (1, value)

        items.sort(key=key, reverse=reverse)
        for index, (_, k) in enumerate(items):
            self.tree.move(k, "", index)
        self.tree.heading(col, command=lambda: self.sort_tree(col, not reverse))

    def show_stats(self):
        df = self._source_trades()
        if df.empty:
            return
        report = make_stats_report(df)
        win = tk.Toplevel(self)
        win.title(f"Trade statistics - {self.trade_source_var.get()}")
        win.geometry("1050x780")
        text = tk.Text(win, wrap="none", font=("Consolas", 10))
        y = ttk.Scrollbar(win, orient=tk.VERTICAL, command=text.yview)
        x = ttk.Scrollbar(win, orient=tk.HORIZONTAL, command=text.xview)
        text.configure(yscrollcommand=y.set, xscrollcommand=x.set)
        text.grid(row=0, column=0, sticky="nsew")
        y.grid(row=0, column=1, sticky="ns")
        x.grid(row=1, column=0, sticky="ew")
        win.rowconfigure(0, weight=1)
        win.columnconfigure(0, weight=1)
        text.insert("1.0", report)
        text.configure(state="disabled")


if __name__ == "__main__":
    config.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    app = TradeReviewApp()
    app.mainloop()
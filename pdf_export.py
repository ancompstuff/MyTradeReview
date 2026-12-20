"""Export generated trade charts as monthly or combined PDF reports."""

from __future__ import annotations

import re
import textwrap
from pathlib import Path
import pandas as pd
import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.backends.backend_pdf import PdfPages

from charting import create_trade_figure


def _format_pdf_times(fig, preserve_axes=()):
    fig.subplots_adjust(bottom=0.09)
    for axis in fig.axes:
        if not axis.axison and axis not in preserve_axes:
            for text in axis.texts:
                text.set_transform(fig.transFigure)
                text.set_position((0.07, 0.02))
    canvas = FigureCanvasAgg(fig)
    canvas.draw()
    for axis in fig.axes:
        labels = axis.get_xticklabels()
        if not labels or not all(re.fullmatch(r"\d{2}:\d{2}(?::\d{2})?", label.get_text()) for label in labels):
            continue
        axis.tick_params(axis="x", labelrotation=45)
        for label in labels:
            label.set_horizontalalignment("right")
            label.set_rotation_mode("anchor")
        canvas.draw()
        renderer = canvas.get_renderer()
        positions = axis.get_xticks()
        keep = []
        right_edge = float("-inf")
        for position, label in zip(positions, axis.get_xticklabels()):
            bbox = label.get_window_extent(renderer)
            if bbox.x0 >= right_edge + 2:
                keep.append((position, label.get_text()))
                right_edge = bbox.x1
        axis.set_xticks([position for position, _ in keep],
                        [text for _, text in keep], rotation=45, ha="right", rotation_mode="anchor")


def _add_review_data_panel(fig, trade: pd.Series) -> None:
    fig.subplots_adjust(right=0.72)
    panel = fig.add_axes([0.75, 0.055, 0.23, 0.89])
    panel.set_axis_off()
    panel.text(0.02, 0.98, "Entry review", fontsize=11, fontweight="bold", va="top")

    fields = (
        ("Grade", trade.get("process_grade", "Unreviewed"), 0.86),
        ("Setup", trade.get("setup", ""), 0.73),
        ("Primary tag", trade.get("mistake_tag", ""), 0.60),
    )
    for label, value, top in fields:
        panel.text(0.03, top, label, fontsize=8, fontweight="bold", va="bottom")
        box = Rectangle((0.02, top - 0.095), 0.96, 0.075, fill=False,
                        edgecolor="#6b7280", linewidth=0.8)
        panel.add_patch(box)
        value = "" if value is None or pd.isna(value) else str(value).strip()
        if value:
            panel.text(0.045, top - 0.058, value, fontsize=8, va="center")

    panel.text(0.03, 0.455, "Notes", fontsize=8, fontweight="bold", va="bottom")
    notes_box = Rectangle((0.02, 0.04), 0.96, 0.39, fill=False,
                          edgecolor="#6b7280", linewidth=0.8)
    panel.add_patch(notes_box)
    notes = trade.get("notes", "")
    notes = "" if notes is None or pd.isna(notes) else str(notes).strip()
    if notes:
        width_points = fig.get_figwidth() * 72 * 0.23 * 0.92
        height_points = fig.get_figheight() * 72 * 0.89 * 0.35
        font_size = 8.0
        while True:
            chars_per_line = max(8, int(width_points / (font_size * 0.52)))
            wrapped = "\n".join(
                "\n".join(textwrap.wrap(
                    paragraph, width=chars_per_line,
                    break_long_words=True, break_on_hyphens=False,
                ))
                for paragraph in notes.splitlines()
            )
            line_count = max(1, len(wrapped.splitlines()))
            if line_count * font_size * 1.2 <= height_points or font_size <= 2:
                break
            font_size = max(2.0, font_size - 0.5)
        text = panel.text(0.045, 0.415, wrapped, fontsize=font_size, va="top",
                          linespacing=1.15, clip_on=True)
        text.set_clip_path(notes_box)


def generate_trade_pdfs(
    trades: pd.DataFrame,
    markets: dict[str, pd.DataFrame],
    output_dir: Path,
    status_callback=None,
    prefix: str = "Trade Review",
    split_by_month: bool = True,
) -> tuple[list[Path], list[str]]:
    if trades is None or trades.empty:
        raise ValueError("There are no trades loaded.")

    df = trades.copy()
    df["EntryDT"] = pd.to_datetime(df["EntryDT"], errors="coerce")
    df = df.dropna(subset=["EntryDT"]).sort_values("EntryDT")

    pdf_dir = Path(output_dir) / "PDFs"
    pdf_dir.mkdir(parents=True, exist_ok=True)

    results: list[Path] = []
    problems: list[str] = []

    safe_prefix = "".join(c for c in prefix if c.isalnum() or c in (" ", "_", "-")).strip()

    if split_by_month:
        groups = [(period.strftime('%Y-%m'), group) for period, group in df.groupby(df["EntryDT"].dt.to_period("M"), sort=True)]
    else:
        groups = [("All_Selected", df)]

    for group_key, group_df in groups:
        if split_by_month:
            pdf_path = pdf_dir / f"{group_key} - {safe_prefix}.pdf"
            pdf_title = f"{safe_prefix} - {group_key}"
        else:
            pdf_path = pdf_dir / f"{safe_prefix} ({len(group_df)} Trades).pdf"
            pdf_title = f"{safe_prefix} - All Selected Trades"

        if status_callback:
            status_callback(f"Creating {pdf_path.name} ({len(group_df)} trades)...")

        pages_written = 0

        with PdfPages(pdf_path) as pdf:
            pdf.infodict()["Title"] = pdf_title
            pdf.infodict()["Author"] = "MyTradeReview"

            for _, trade in group_df.iterrows():
                market = markets.get(trade["Root"])
                if market is None or market.empty:
                    problems.append(
                        f"{trade['Ativo']} {trade['EntryDT']:%d/%m/%Y %H:%M:%S}: "
                        f"no {trade['Root']} market data loaded"
                    )
                    continue

                try:
                    fig = create_trade_figure(market, trade)
                    _format_pdf_times(fig)
                    pdf.savefig(fig)
                    plt.close(fig)
                    pages_written += 1
                except Exception as exc:
                    problems.append(
                        f"{trade['Ativo']} {trade['EntryDT']:%d/%m/%Y %H:%M:%S}: {exc}"
                    )

        if pages_written:
            results.append(pdf_path)
        else:
            try:
                pdf_path.unlink()
            except FileNotFoundError:
                pass

    if not results:
        detail = "\n".join(problems[:10])
        raise RuntimeError(
            "No trade charts could be written to PDF."
            + (f"\n\n{detail}" if detail else "")
        )

    if status_callback:
        status_callback(f"Finished: {len(results)} PDF(s) created in {pdf_dir}")

    return results, problems


def generate_daily_trade_pdf(
    day_trades: pd.DataFrame,
    markets: dict[str, pd.DataFrame],
    pdf_path: str | Path,
    tick_parquet: Path | None = None,
    status_callback=None,
    markets_15min: dict[str, pd.DataFrame] | None = None,
    include_review_data: bool = False,
) -> tuple[Path, list[str]]:
    """Write the overview, 15-minute context, statistics and trade plots to one PDF."""
    import tick_loader
    import config
    from charting import (create_day_figure, create_trade_figure, create_scalp_figure,
                          create_market_figure, _create_group_trade_figure)
    from stats import create_stats_figure

    if day_trades is None or day_trades.empty:
        raise ValueError("There are no trades for the selected day.")

    output = Path(pdf_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    day_trades = day_trades.copy().sort_values("EntryDT").reset_index(drop=True)
    session_date = pd.Timestamp(day_trades["EntryDT"].iloc[0]).date()
    source = str(day_trades["Source"].iloc[0]) if "Source" in day_trades.columns else ""
    problems: list[str] = []
    pages_written = 0

    if status_callback:
        status_callback("Creating daily overview page...")

    with PdfPages(output) as pdf:
        title = "Reviewed Charts" if include_review_data else "Daily Trade Review"
        pdf.infodict()["Title"] = f"{title} - {source} - {session_date:%d/%m/%Y}"
        pdf.infodict()["Author"] = "MyTradeReview"

        roots = day_trades["Root"].dropna().unique().tolist()
        overview_market = next((markets.get(root) for root in roots if markets.get(root) is not None), None)
        overview_error = None
        if overview_market is not None:
            try:
                last_trade_dt = pd.Timestamp(max(day_trades["ExitDT"].max(), day_trades["EntryDT"].max()))
                fig = create_day_figure(
                    overview_market, day_trades, session_date,
                    end_dt=last_trade_dt + pd.Timedelta(minutes=30),
                    show_trades=True,
                )
                _format_pdf_times(fig)
                pdf.savefig(fig, orientation="landscape", bbox_inches="tight")
                plt.close(fig)
                pages_written += 1
            except Exception as exc:
                overview_error = f"Could not create day overview: {exc}"
        else:
            overview_error = "Could not create day overview: no market data loaded."
        if overview_error:
            problems.append(overview_error)
            fig = plt.figure(figsize=(11.69, 8.27))
            fig.text(0.5, 0.55, "Day overview unavailable", ha="center", fontsize=18)
            fig.text(0.5, 0.45, overview_error, ha="center", fontsize=12)
            pdf.savefig(fig, orientation="landscape", bbox_inches="tight")
            plt.close(fig)

        if overview_market is not None:
            if status_callback:
                status_callback("Creating open-to-close market page...")
            try:
                fig = create_day_figure(overview_market, day_trades, session_date, show_trades=False)
                _format_pdf_times(fig)
                pdf.savefig(fig, orientation="landscape", bbox_inches="tight")
                plt.close(fig)
                pages_written += 1
            except Exception as exc:
                problems.append(f"Could not create open-to-close overview: {exc}")

        for key, label in (("WIN", "WINFUT"), ("DOLLAR", "Dollar")):
            if status_callback:
                status_callback(f"Creating {label} market page...")
            try:
                fig = create_market_figure((markets_15min or {}).get(key), label)
                _format_pdf_times(fig)
                pages_written += 1
            except ValueError as exc:
                problems.append(str(exc))
                fig = plt.figure(figsize=(11.69, 8.27))
                fig.text(0.5, 0.55, f"{label} chart", ha="center", fontsize=18)
                fig.text(0.5, 0.45, str(exc), ha="center", fontsize=12)
            pdf.savefig(fig, orientation="landscape", bbox_inches="tight")
            plt.close(fig)

        if status_callback:
            status_callback("Creating statistics page...")
        try:
            fig = create_stats_figure(day_trades, f"Daily statistics - {source} - {session_date:%d/%m/%Y}")
            pdf.savefig(fig, orientation="landscape", bbox_inches="tight")
            plt.close(fig)
            pages_written += 1
        except Exception as exc:
            problems.append(f"Could not create statistics page: {exc}")

        if "PositionId" in day_trades.columns:
            groups = []
            for _, group in day_trades.groupby("PositionId", sort=False):
                if group.empty:
                    continue
                groups.append(group.sort_values("ExitDT").reset_index(drop=True))
        else:
            groups = [day_trades.loc[[i]].copy() for i in range(len(day_trades))]

        for index, group in enumerate(groups, start=1):
            trade = group.iloc[0]
            if status_callback:
                status_callback(f"Creating individual trade page {index} of {len(groups)}...")

            market = markets.get(trade["Root"])
            if market is None or market.empty:
                problems.append(f"Trade {trade['Ativo']} {trade['EntryDT']}: no market data loaded")
                continue

            try:
                group_duration = max((group["ExitDT"].max() - trade["EntryDT"]).total_seconds(), 0.0)
                fig = None
                label_axes = ()
                if tick_parquet is not None and group_duration <= config.SCALP_AUTO_MAX_SEC:
                    tick_size = config.TICK_SIZE.get(trade["Root"], 0.01)
                    span_trade = trade.copy()
                    span_trade["ExitDT"] = group["ExitDT"].max()
                    bars, view_start, view_end = tick_loader.prepare_scalp_bars(tick_parquet, span_trade, tick_size)
                    fig = create_scalp_figure(trade, bars, view_start, view_end, tick_size,
                                              group=group, include_trade_labels=include_review_data)
                    if include_review_data:
                        label_axes = (fig.axes[0],)
                elif include_review_data and len(group) > 1:
                    fig = _create_group_trade_figure(market, trade, group)
                else:
                    fig = create_trade_figure(market, trade)

                _format_pdf_times(fig, preserve_axes=label_axes)
                if include_review_data:
                    _add_review_data_panel(fig, trade)
                pdf.savefig(fig, orientation="landscape", bbox_inches="tight")
                plt.close(fig)
                pages_written += 1
            except Exception as exc:
                problems.append(f"Trade {trade['Ativo']} {trade['EntryDT']}: {exc}")

    if pages_written == 0:
        try:
            output.unlink()
        except FileNotFoundError:
            pass
        raise RuntimeError("No PDF pages could be created.")

    if status_callback:
        status_callback(f"Finished: PDF created at {output}")
    return output, problems
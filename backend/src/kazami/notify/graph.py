"""日報用グラフ（PNG）。旧・兎和野高原スクリプトのグラフ（気温の折れ線＋積雪深の棒）を引き継ぐ。"""

from __future__ import annotations

import io
from datetime import date

from .compose import DailyPoint


def render_daily_graph(points: list[DailyPoint], *, station_label: str, day: date) -> bytes:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    # 日本語フォントの有無に依存しないよう、図中の文字は英数字にする
    hours = [p.observed_at.hour or 24 for p in points]
    temps = [p.temp for p in points]
    snows = [p.snow if p.snow is not None else 0 for p in points]
    has_snow = any(p.snow is not None for p in points)

    fig, ax1 = plt.subplots(figsize=(10, 5))
    try:
        ax1.set_xlabel("Hour (JST)")
        ax1.set_ylabel("Temperature (degC)", color="tab:red")
        ax1.plot(hours, [t if t is not None else float("nan") for t in temps], color="tab:red", marker="o")
        ax1.tick_params(axis="y", labelcolor="tab:red")
        ax1.set_xticks(range(1, 25))
        ax1.set_xlim(0.5, 24.5)
        ax1.grid(True, linestyle="--", alpha=0.6)
        if has_snow:
            ax2 = ax1.twinx()
            ax2.set_ylabel("Snow depth (cm)", color="tab:blue")
            ax2.bar(hours, snows, color="tab:blue", alpha=0.3)
            ax2.tick_params(axis="y", labelcolor="tab:blue")
            ax2.set_ylim(bottom=0)
        ax1.set_title(f"{station_label}  {day:%Y-%m-%d}  (hourly AMeDAS, JMA)")
        buffer = io.BytesIO()
        fig.savefig(buffer, format="png", dpi=100, bbox_inches="tight")
        return buffer.getvalue()
    finally:
        plt.close(fig)

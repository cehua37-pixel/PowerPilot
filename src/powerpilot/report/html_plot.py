"""Standalone Plotly report for the nominal Buck transient."""

from pathlib import Path

import plotly.graph_objects as go
from plotly.subplots import make_subplots


def write_waveform(path: Path, wave: dict, metrics: dict) -> None:
    p = metrics["inputs"]
    t = wave["time"] * 1e6
    start = metrics["window_start_s"] * 1e6
    fig = make_subplots(
        rows=3,
        cols=2,
        shared_xaxes="columns",
        horizontal_spacing=0.09,
        vertical_spacing=0.08,
        subplot_titles=[
            "启动至稳态",
            f"末 {metrics['window_cycles']} 周期 · {start:g}–{t[-1]:g} µs",
        ],
    )
    traces = [
        ("v(out)", "V(out) · V", "#00776e"),
        ("i(l1)", "I(L1) · A", "#3457c5"),
        ("v(sw)", "V(sw) · V", "#bd5314"),
    ]
    for row, (name, label, color) in enumerate(traces, 1):
        for col, mask in [(1, slice(None)), (2, t >= start)]:
            fig.add_trace(
                go.Scattergl(
                    x=t[mask],
                    y=wave[name][mask],
                    mode="lines",
                    name=label,
                    line={"color": color, "width": 1.5},
                    hovertemplate="%{x:.4f} µs · %{y:.5f}<extra>%{fullData.name}</extra>",
                ),
                row=row,
                col=col,
            )
            fig.update_yaxes(title_text=label, row=row, col=col)
    fig.add_vrect(
        x0=start, x1=t[-1], fillcolor="#00776e", opacity=0.12, line_width=0, col=1, row="all"
    )
    fig.update_xaxes(title_text="时间 / µs", row=3)
    fig.update_layout(
        template="plotly_white",
        height=680,
        showlegend=False,
        margin={"t": 65, "b": 55, "l": 65, "r": 25},
        font_color="#193246",
    )
    chart = fig.to_html(full_html=False, include_plotlyjs=True, config={"displaylogo": False})
    cards = [
        ("输出均值", f"{metrics['vout_avg_v']:.5f} V"),
        ("输出纹波", f"{metrics['vout_ripple_mv']:.3f} mV pp"),
        ("电感电流均值", f"{metrics['il_avg_a']:.5f} A"),
        ("电流纹波", f"{metrics['il_ripple_a']:.5f} A pp"),
        ("全窗电流为正", "是 · CCM" if metrics["is_ccm"] else "否"),
    ]
    summary = "".join(f"<div>{label}<strong>{value}</strong></div>" for label, value in cards)
    path.write_text(
        f"""<!doctype html>
<html lang="zh-CN"><meta charset="utf-8"><title>PowerPilot | 同步 Buck</title>
<style>
body {{background:#eef3f6;color:#193246;font:15px system-ui;margin:2% auto;width:94%;max-width:1520px}}
header {{background:#123147;color:white;padding:24px 30px;border-radius:14px 14px 0 0}}
small {{color:#78e6d4;letter-spacing:2px}} h1 {{font-size:25px;margin:10px 0}}
section {{display:flex;flex-wrap:wrap;gap:1px}} section div {{background:white;flex:1;padding:18px}}
strong {{display:block;color:#00776e;margin-top:6px;font-size:21px;white-space:nowrap}}
</style><header><small>POWERPILOT / 01 &nbsp; NGSPICE</small>
<h1>同步 Buck · 开环瞬态</h1>
{p["vin_v"]} V 输入　{p["fsw_hz"] / 1000:g} kHz　占空比 {p["duty"]:.3%}　负载 {p["rload_ohm"]:.4f} Ω　
L {p["l_h"] * 1e6:g} µH　C {p["c_f"] * 1e6:g} µF</header>
<section>{summary}</section>{chart}
<p>左列高亮区对应右列测量窗口。均值按时间加权，纹波取峰峰值。拖动放大，双击复位。</p>
<p>固定占空比启动，无软启动及死区。稳态数据仅用于开环仿真验证。</p></html>""",
        encoding="utf-8",
    )

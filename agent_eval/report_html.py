"""HTML report generator — table-based test reports + summary overview."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from agent_eval.models import EvalReport, PromptContext


_RATING_COLORS = {"A": "#22c55e", "B": "#3b82f6", "C": "#f59e0b", "D": "#ef4444"}

_CSS = """\
body { font-family: Arial, sans-serif; margin: 0; padding: 20px; background: #f8f9fa; color: #333; }
.container { max-width: 1600px; margin: 0 auto; background: white; border-radius: 8px; box-shadow: 0 2px 8px rgba(0,0,0,0.1); overflow: hidden; }
.header { background: #2563eb; color: white; padding: 20px 24px; }
.header h1 { margin: 0; font-size: 22px; }
.header p { margin: 4px 0 0; opacity: 0.85; font-size: 14px; }
.stats { display: flex; gap: 16px; padding: 16px 24px; background: #f8fafc; border-bottom: 1px solid #e5e7eb; }
.stat { text-align: center; flex: 1; }
.stat .num { font-size: 28px; font-weight: bold; }
.stat .label { font-size: 12px; color: #666; }
.content { padding: 0 24px 24px; }
table { width: 100%; border-collapse: collapse; font-size: 13px; margin-top: 16px; }
th { background: #f1f5f9; padding: 10px 8px; text-align: left; border-bottom: 2px solid #ddd; position: sticky; top: 0; z-index: 1; }
td { padding: 8px; border-bottom: 1px solid #eee; vertical-align: top; }
tr:hover { background: #f8fafc; }
.badge { color: white; padding: 2px 10px; border-radius: 4px; font-weight: bold; font-size: 12px; }
.turns-detail { margin: 8px 0; padding: 12px; background: #f8fafc; border-radius: 6px; border: 1px solid #e5e7eb; }
.turn { margin: 6px 0; padding: 8px 12px; border-radius: 4px; }
.turn-user { background: #eff6ff; border-left: 3px solid #3b82f6; }
.turn-ai { background: #f0fdf4; border-left: 3px solid #22c55e; }
.turn-transfer { background: #fef2f2; border-left: 3px solid #ef4444; font-weight: bold; }
.turn-label { font-size: 11px; color: #666; margin-bottom: 2px; }
details summary { cursor: pointer; color: #2563eb; font-size: 12px; }
details summary:hover { text-decoration: underline; }
.resource-tag { display: inline-block; background: #e0f2fe; color: #0369a1; padding: 1px 6px; border-radius: 3px; font-size: 11px; margin: 1px; }
.resource-tag.product { background: #fef3c7; color: #92400e; }
.section-title { font-size: 18px; font-weight: bold; color: #1a1a1a; margin: 24px 0 8px; padding-bottom: 6px; border-bottom: 2px solid #2563eb; }
.agent-perspective { background: #fffbeb; border: 1px solid #fde68a; border-radius: 6px; padding: 10px 14px; margin: 8px 0; font-size: 13px; }
.suggestion-box { background: #fef2f2; border: 1px solid #fecaca; border-radius: 6px; padding: 10px 14px; margin: 8px 0; font-size: 13px; }
"""


def _now_str() -> str:
    tz = timezone(timedelta(hours=8))
    return datetime.now(tz).strftime("%Y-%m-%d %H:%M")


def _badge(rating: str) -> str:
    color = _RATING_COLORS.get(rating, "#999")
    return f'<span class="badge" style="background:{color}">{rating}</span>'


def _format_resources_html(resources: list[dict[str, Any]]) -> str:
    if not resources:
        return "—"
    parts: list[str] = []
    seen: set[str] = set()
    for r in resources:
        rtype = r.get("type", "")
        rid = r.get("id", "")
        if rtype == "knowledge":
            q = r.get("question", "")
            label = f"{rid}: {q}" if q else rid
            css = "resource-tag"
        elif rtype == "product":
            title = r.get("title", "")
            label = f"{rid}: {title[:30]}" if title else rid
            css = "resource-tag product"
        else:
            continue
        if label not in seen:
            seen.add(label)
            parts.append(f'<span class="{css}">{label}</span>')
    return " ".join(parts) if parts else "—"


def _format_tools_html(tool_path: list[str]) -> str:
    if not tool_path:
        return "—"
    return " → ".join(f"<code>{t}</code>" for t in tool_path)


def _aggregate_tokens(result: Any) -> int:
    if result.iter_usages:
        return sum((iu.get("prompt_tokens", 0) or 0) + (iu.get("completion_tokens", 0) or 0) for iu in result.iter_usages)
    return (result.usage.get("prompt_tokens", 0) or 0) + (result.usage.get("completion_tokens", 0) or 0)


def _render_turns(turns: list[dict[str, Any]]) -> str:
    """Render multi-turn conversation as expandable HTML."""
    if not turns or len(turns) <= 1:
        return ""
    html = '<div class="turns-detail">'
    for t in turns:
        turn_num = t.get("turn", "?")
        user = t.get("user", "")
        reply = t.get("reply", "")
        is_transfer = t.get("is_transfer", False)
        elapsed = t.get("elapsed", "")
        elapsed_str = f" ({elapsed}s)" if elapsed else ""

        html += f'<div class="turn turn-user"><div class="turn-label">👤 Turn {turn_num}{elapsed_str}</div>{user}</div>'
        css = "turn turn-transfer" if is_transfer else "turn turn-ai"
        transfer_tag = ' 🔀 TRANSFER' if is_transfer else ''
        html += f'<div class="{css}"><div class="turn-label">🤖 AI{transfer_tag}</div>{reply[:500]}</div>'
    html += '</div>'
    return html


# ── Test Report (table-based) ──


def build_test_report_html(report: EvalReport, prompt_context: PromptContext | None = None) -> str:
    """Build HTML test report — works for both FAQ and Scenario."""
    ts = _now_str()
    is_scenario = report.test_type == "scenario"
    title = f"{report.agent_name} — {'Scenario' if is_scenario else 'FAQ'} 測試報告"

    rd = report.rating_distribution
    a, b, c, d = rd.get("A", 0), rd.get("B", 0), rd.get("C", 0), rd.get("D", 0)
    multi_count = sum(1 for r in report.results if r.turns and len(r.turns) > 1)

    meta_parts = [
        f"環境：{report.env}",
        f"時間：{ts}",
        f"題數：{report.total_cases}",
    ]
    if is_scenario and multi_count:
        meta_parts.append(f"多輪：{multi_count} 題")
    meta_parts.append(f"通過率：{report.pass_count}/{report.total_cases}")

    # Stats bar
    stats_html = f"""
    <div class="stats">
        <div class="stat"><div class="num">{report.total_cases}</div><div class="label">總題數</div></div>
        <div class="stat"><div class="num" style="color:#22c55e">{a}</div><div class="label">A 完美</div></div>
        <div class="stat"><div class="num" style="color:#3b82f6">{b}</div><div class="label">B 良好</div></div>
        <div class="stat"><div class="num" style="color:#f59e0b">{c}</div><div class="label">C 有問題</div></div>
        <div class="stat"><div class="num" style="color:#ef4444">{d}</div><div class="label">D 嚴重</div></div>
        <div class="stat"><div class="num">{report.total_tokens:,}</div><div class="label">Tokens</div></div>
        <div class="stat"><div class="num">${report.total_cost:.4f}</div><div class="label">成本</div></div>
    </div>"""

    # Table rows
    rows = ""
    eval_map = {ev.index: ev for ev in report.evaluations}

    if is_scenario:
        thead = "<tr><th style='width:30px'>#</th><th>Q（使用者訊息）</th><th>場景</th><th style='width:50px'>評級</th><th style='width:40px'>輪數</th><th>測試路徑</th><th style='width:50px'>耗時</th><th>詳細</th></tr>"
    else:
        thead = "<tr><th style='width:30px'>#</th><th>Q（使用者訊息）</th><th>A（摘要）</th><th>場景</th><th>參考資料</th><th style='width:50px'>評級</th><th style='width:50px'>耗時</th><th style='width:50px'>Tokens</th><th>評語</th></tr>"

    for i, r in enumerate(report.results):
        ev = eval_map.get(i)
        rating = ev.rating if ev else "?"
        comment = (ev.comment if ev else "")[:200]
        tokens = _aggregate_tokens(r)
        tools = _format_tools_html(r.tool_path)
        resources = _format_resources_html(r.resources)
        reply_short = r.reply[:150] + ("..." if len(r.reply) > 150 else "")
        has_turns = r.turns and len(r.turns) > 1

        if is_scenario:
            branch = r.branch_path or "—"
            turn_count = len(r.turns) if r.turns else 1

            # Build expandable detail card
            detail_parts = [f'<div style="font-size:12px;line-height:1.7;padding:8px 0">']
            detail_parts.append(f'<b>A：</b>{r.reply[:300]}{"..." if len(r.reply) > 300 else ""}<br>')
            detail_parts.append(f'<b>工具：</b>{tools}<br>')
            detail_parts.append(f'<b>參考資料：</b>{resources}<br>')
            detail_parts.append(f'<b>Tokens：</b>{tokens:,}<br>')
            detail_parts.append(f'<b>評語：</b>{comment}')
            if has_turns:
                detail_parts.append(_render_turns(r.turns))
            detail_parts.append('</div>')
            detail_html = f'<details><summary>展開詳細</summary>{"".join(detail_parts)}</details>'

            rows += f"""<tr>
<td>{i+1}</td>
<td>{r.message}</td>
<td><code style="font-size:11px">{r.triggered_scenario or r.scenario}</code></td>
<td style="text-align:center">{_badge(rating)}</td>
<td style="text-align:center">{turn_count}</td>
<td style="font-size:12px">{branch}</td>
<td style="text-align:right">{r.elapsed_sec}s</td>
<td>{detail_html}</td>
</tr>"""
        else:
            rows += f"""<tr>
<td>{i+1}</td>
<td style="max-width:250px">{r.message}</td>
<td style="max-width:300px;font-size:12px">{reply_short}</td>
<td><code style="font-size:11px">{r.triggered_scenario or r.scenario}</code></td>
<td style="font-size:12px">{resources}</td>
<td style="text-align:center">{_badge(rating)}</td>
<td style="text-align:right">{r.elapsed_sec}s</td>
<td style="text-align:right">{tokens:,}</td>
<td style="max-width:250px;font-size:12px">{comment}</td>
</tr>"""

    # B-rating Agent Perspective section
    b_section = ""
    b_cases = [(i, r, eval_map.get(i)) for i, r in enumerate(report.results) if eval_map.get(i) and eval_map[i].rating == "B" and eval_map[i].agent_perspective]
    if b_cases:
        b_section = '<div class="section-title">B 評級 — Agent 觀點分析</div>'
        for i, r, ev in b_cases:
            b_section += f"""<div class="agent-perspective">
<strong>#{i+1}</strong> {r.message[:60]}
<br><em>Agent 觀點：</em>{ev.agent_perspective[:300]}
</div>"""

    # C/D Error section
    cd_section = ""
    cd_cases = [(i, r, eval_map.get(i)) for i, r in enumerate(report.results) if eval_map.get(i) and eval_map[i].rating in ("C", "D")]
    if cd_cases:
        cd_section = '<div class="section-title">錯誤分析與建議</div>'
        for i, r, ev in cd_cases:
            cd_section += f"""<div class="suggestion-box">
<strong>#{i+1} [{ev.error_category}]</strong> {_badge(ev.rating)} {r.message[:60]}
<br><em>建議：</em>{ev.suggestion[:300]}
</div>"""

    return f"""<!DOCTYPE html>
<html lang="zh-TW">
<head><meta charset="utf-8"><title>{title}</title><style>{_CSS}</style></head>
<body>
<div class="container">
    <div class="header">
        <h1>🧪 {title}</h1>
        <p>{' | '.join(meta_parts)}</p>
    </div>
    {stats_html}
    <div class="content">
        <table>{thead}{rows}</table>
        {b_section}
        {cd_section}
    </div>
</div>
</body>
</html>"""


# ── Summary Report (overview only, no per-item) ──


def build_summary_html(
    agent_name: str,
    env: str,
    faq_report: EvalReport | None,
    scenario_report: EvalReport | None,
    llm_insights: str = "",
    llm_recommendations: str = "",
) -> str:
    """Build HTML summary — statistics only, no per-item results."""
    ts = _now_str()

    total_cases = total_pass = total_tokens = 0
    total_cost = 0.0
    total_elapsed = 0.0
    total_rd: dict[str, int] = {"A": 0, "B": 0, "C": 0, "D": 0}

    for rpt in (faq_report, scenario_report):
        if rpt is None:
            continue
        total_cases += rpt.total_cases
        total_pass += rpt.pass_count
        total_tokens += rpt.total_tokens
        total_cost += rpt.total_cost
        total_elapsed += rpt.total_elapsed_sec
        for k in ("A", "B", "C", "D"):
            total_rd[k] += rpt.rating_distribution.get(k, 0)

    pass_pct = f"{total_pass / total_cases * 100:.0f}%" if total_cases else "0%"

    def _report_row(label: str, rpt: EvalReport | None) -> str:
        if rpt is None:
            return ""
        rd = rpt.rating_distribution
        pct = f"{rpt.pass_count / rpt.total_cases * 100:.0f}%" if rpt.total_cases else "0%"
        return f"""<tr>
<td><strong>{label}</strong></td>
<td>{rpt.total_cases}</td><td>{rpt.pass_count}</td><td>{pct}</td>
<td style="color:#22c55e;font-weight:bold">{rd.get('A',0)}</td>
<td style="color:#3b82f6;font-weight:bold">{rd.get('B',0)}</td>
<td style="color:#f59e0b;font-weight:bold">{rd.get('C',0)}</td>
<td style="color:#ef4444;font-weight:bold">{rd.get('D',0)}</td>
<td>{rpt.total_tokens:,}</td><td>${rpt.total_cost:.4f}</td></tr>"""

    # Error summary
    error_counts: dict[str, dict[str, Any]] = {}
    for rpt in (faq_report, scenario_report):
        if rpt is None:
            continue
        for i, ev in enumerate(rpt.evaluations):
            if ev.rating not in ("C", "D"):
                continue
            cat = ev.error_category or "unknown"
            if cat == "none":
                continue
            if cat not in error_counts:
                r = rpt.results[i] if i < len(rpt.results) else None
                error_counts[cat] = {"count": 0, "typical": (r.message[:40] if r else ""), "suggestion": ev.suggestion[:150]}
            error_counts[cat]["count"] += 1

    error_rows = ""
    if error_counts:
        for cat, info in sorted(error_counts.items(), key=lambda x: -x[1]["count"]):
            error_rows += f"<tr><td>{cat}</td><td>{info['count']}</td><td>{info['typical']}</td><td style='font-size:12px'>{info['suggestion']}</td></tr>"

    # Test Insights — LLM-generated overall analysis
    insights_html = ""
    if llm_insights:
        insights_html = f'<div class="section-title">🔍 測試洞察</div><div style="background:#f0f9ff;border:1px solid #bae6fd;border-radius:6px;padding:16px;margin:8px 0;font-size:13px;line-height:1.8;white-space:pre-wrap">{llm_insights}</div>'

    # Optimization recommendations — LLM-generated actionable items for users
    rec_html = ""
    if llm_recommendations:
        rec_html = f'<div class="section-title">📝 建議優化項目</div><div style="background:#f0fdf4;border:1px solid #bbf7d0;border-radius:6px;padding:16px;margin:8px 0;font-size:13px;line-height:1.8;white-space:pre-wrap">{llm_recommendations}</div>'

    return f"""<!DOCTYPE html>
<html lang="zh-TW">
<head><meta charset="utf-8"><title>{agent_name} — 測試總覽</title><style>{_CSS}</style></head>
<body>
<div class="container">
    <div class="header">
        <h1>📊 {agent_name} — 測試總覽</h1>
        <p>環境：{env} | 時間：{ts} | 總題數：{total_cases} | 通過率：{pass_pct} | Tokens：{total_tokens:,} | 成本：${total_cost:.4f}</p>
    </div>
    <div class="stats">
        <div class="stat"><div class="num">{total_cases}</div><div class="label">總題數</div></div>
        <div class="stat"><div class="num" style="color:#22c55e">{total_pass}</div><div class="label">通過</div></div>
        <div class="stat"><div class="num" style="color:#22c55e">{total_rd['A']}</div><div class="label">A</div></div>
        <div class="stat"><div class="num" style="color:#3b82f6">{total_rd['B']}</div><div class="label">B</div></div>
        <div class="stat"><div class="num" style="color:#f59e0b">{total_rd['C']}</div><div class="label">C</div></div>
        <div class="stat"><div class="num" style="color:#ef4444">{total_rd['D']}</div><div class="label">D</div></div>
    </div>
    <div class="content">
        <div class="section-title">測試概覽</div>
        <table>
        <tr><th>測試類型</th><th>題數</th><th>通過</th><th>通過率</th><th>A</th><th>B</th><th>C</th><th>D</th><th>Tokens</th><th>成本</th></tr>
        {_report_row('FAQ', faq_report)}
        {_report_row('Scenario', scenario_report)}
        <tr style="font-weight:bold;border-top:2px solid #333">
            <td>合計</td><td>{total_cases}</td><td>{total_pass}</td><td>{pass_pct}</td>
            <td style="color:#22c55e">{total_rd['A']}</td><td style="color:#3b82f6">{total_rd['B']}</td>
            <td style="color:#f59e0b">{total_rd['C']}</td><td style="color:#ef4444">{total_rd['D']}</td>
            <td>{total_tokens:,}</td><td>${total_cost:.4f}</td>
        </tr>
        </table>

        {insights_html}

        {'<div class="section-title">主要問題</div><table><tr><th>錯誤類型</th><th>數量</th><th>典型案例</th><th>建議</th></tr>' + error_rows + '</table>' if error_rows else ''}

        {rec_html}
    </div>
</div>
</body>
</html>"""

"""Unified single-page HTML report with tab navigation."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from agent_eval.models import EvalReport, PromptContext


_RATING_COLORS = {"A": "#22c55e", "B": "#3b82f6", "C": "#f59e0b", "D": "#ef4444"}

_CSS = """\
* { box-sizing: border-box; }
body { font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Arial, sans-serif; margin: 0; padding: 0; background: #f1f5f9; color: #333; }
.page { max-width: 1400px; margin: 0 auto; }
.header { background: linear-gradient(135deg, #1e40af 0%, #3b82f6 100%); color: white; padding: 28px 32px; }
.header h1 { margin: 0; font-size: 24px; font-weight: 700; }
.header .meta { margin-top: 6px; font-size: 14px; opacity: 0.85; }

/* Tabs */
.tabs { display: flex; background: #1e3a8a; padding: 0 32px; gap: 0; }
.tab { padding: 12px 24px; color: rgba(255,255,255,0.7); cursor: pointer; font-size: 14px; font-weight: 500; border-bottom: 3px solid transparent; transition: all 0.2s; }
.tab:hover { color: white; background: rgba(255,255,255,0.05); }
.tab.active { color: white; border-bottom-color: #fbbf24; background: rgba(255,255,255,0.1); }
.tab-content { display: none; padding: 24px 32px; background: white; min-height: 400px; }
.tab-content.active { display: block; }

/* Stats */
.stats-row { display: flex; gap: 12px; margin-bottom: 20px; flex-wrap: wrap; }
.stat-card { flex: 1; min-width: 100px; background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 8px; padding: 16px; text-align: center; }
.stat-card .num { font-size: 32px; font-weight: 700; }
.stat-card .label { font-size: 12px; color: #64748b; margin-top: 2px; }

/* Tables */
table { width: 100%; border-collapse: collapse; font-size: 13px; margin: 16px 0; }
th { background: #f8fafc; padding: 10px 12px; text-align: left; border-bottom: 2px solid #e2e8f0; font-weight: 600; color: #475569; }
td { padding: 10px 12px; border-bottom: 1px solid #f1f5f9; vertical-align: top; }
tr:hover { background: #fafbfc; }
.expandable-row { cursor: pointer; }
.expandable-row:hover { background: #f0f7ff !important; }
.detail-row td { padding: 0 12px 16px; background: #fafbfc; border-bottom: 2px solid #e2e8f0; }

/* Badge */
.badge { display: inline-block; color: white; padding: 3px 12px; border-radius: 12px; font-weight: 600; font-size: 12px; }

/* Cards */
.card { background: #fff; border: 1px solid #e2e8f0; border-radius: 8px; padding: 16px; margin: 12px 0; }
.card-blue { border-left: 4px solid #3b82f6; background: #f0f9ff; }
.card-yellow { border-left: 4px solid #f59e0b; background: #fffbeb; }
.card-red { border-left: 4px solid #ef4444; background: #fef2f2; }
.card-green { border-left: 4px solid #22c55e; background: #f0fdf4; }

/* Turns */
.turn { margin: 6px 0; padding: 10px 14px; border-radius: 6px; font-size: 13px; line-height: 1.6; }
.turn-user { background: #eff6ff; border-left: 3px solid #3b82f6; }
.turn-ai { background: #f0fdf4; border-left: 3px solid #22c55e; }
.turn-transfer { background: #fef2f2; border-left: 3px solid #ef4444; font-weight: 600; }
.turn-label { font-size: 11px; color: #64748b; margin-bottom: 3px; }

/* Details */
details { margin: 4px 0; }
details summary { cursor: pointer; color: #3b82f6; font-size: 12px; font-weight: 500; padding: 4px 8px; background: #eff6ff; border-radius: 4px; display: inline-block; }
details summary:hover { background: #dbeafe; }
.detail-content { padding: 12px; background: #fafbfc; border-radius: 6px; margin-top: 6px; font-size: 13px; line-height: 1.7; }

/* Resource tags */
.res-tag { display: inline-block; padding: 2px 8px; border-radius: 4px; font-size: 11px; margin: 2px; position: relative; }
.res-know { background: #dbeafe; color: #1e40af; }
.res-prod { background: #fef3c7; color: #92400e; }
.res-tag[title] { cursor: help; }
.res-tag[title]:hover::after {
  content: attr(title);
  position: absolute; left: 0; top: 100%; z-index: 100;
  background: #1e293b; color: white; padding: 8px 12px; border-radius: 6px;
  font-size: 12px; line-height: 1.5; width: max-content; max-width: 350px;
  white-space: pre-wrap; box-shadow: 0 4px 12px rgba(0,0,0,0.2);
  margin-top: 4px; pointer-events: none;
}

/* Section */
.section { margin: 28px 0 12px; padding-bottom: 8px; border-bottom: 2px solid #3b82f6; font-size: 18px; font-weight: 700; color: #1e293b; }

/* Link */
.jump-link { color: #3b82f6; text-decoration: none; font-size: 12px; }
.jump-link:hover { text-decoration: underline; }
.case-link { color: #3b82f6; cursor: pointer; text-decoration: none; font-weight: 600; padding: 1px 4px; border-radius: 3px; }
.case-link:hover { background: #dbeafe; text-decoration: underline; }

/* Insights / Recommendations */
.insight-box { background: #f0f9ff; border: 1px solid #bae6fd; border-radius: 8px; padding: 18px; margin: 12px 0; font-size: 13px; line-height: 1.8; white-space: pre-wrap; }
.rec-box { background: #f0fdf4; border: 1px solid #bbf7d0; border-radius: 8px; padding: 18px; margin: 12px 0; font-size: 13px; line-height: 1.8; white-space: pre-wrap; }
"""

_JS = """\
function toggleDetail(id) {
  const row = document.getElementById(id);
  if (!row) return;
  row.style.display = row.style.display === 'none' ? 'table-row' : 'none';
}
function switchTab(name) {
  document.querySelectorAll('.tab').forEach(t => t.classList.remove('active'));
  document.querySelectorAll('.tab-content').forEach(c => c.classList.remove('active'));
  document.querySelector('.tab[data-tab="'+name+'"]').classList.add('active');
  document.getElementById('tab-'+name).classList.add('active');
}
function jumpTo(id) {
  // Switch to correct tab, then scroll to element
  if (id.startsWith('faq-')) switchTab('faq');
  else if (id.startsWith('sc-')) switchTab('scenario');
  setTimeout(() => {
    const el = document.getElementById(id);
    if (el) { el.scrollIntoView({behavior:'smooth',block:'center'}); el.style.background='#fef9c3'; setTimeout(()=>el.style.background='',2000); }
  }, 100);
}
// Handle hash on load
window.addEventListener('hashchange', () => { const h=location.hash.replace('#',''); if(h) jumpTo(h); });
if (location.hash) { const h=location.hash.replace('#',''); if(h) jumpTo(h); }

// Tooltip for case links
document.addEventListener('mouseover', (e) => {
  const link = e.target.closest('.case-link');
  if (!link) return;
  const id = link.dataset.target;
  const row = document.getElementById(id);
  if (!row) return;
  const q = row.querySelector('td:nth-child(2)');
  if (q && !link._tipSet) {
    link.title = q.textContent.substring(0, 60);
    link._tipSet = true;
  }
});
"""


def _now() -> str:
    return datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M")


def _badge(rating: str) -> str:
    return f'<span class="badge" style="background:{_RATING_COLORS.get(rating, "#94a3b8")}">{rating}</span>'


def _fmt_num(n: int) -> str:
    return f"{n:,}"


def _resources_html(resources: list[dict]) -> str:
    if not resources:
        return "—"
    parts, seen = [], set()
    for r in resources:
        rt, rid = r.get("type", ""), r.get("id", "")
        if rt == "knowledge":
            label = f'{rid}: {r.get("question", "")[:30]}'
            answer = r.get("answer", "")
            tooltip = f'{r.get("question", "")}\n\n{answer}' if answer else r.get("question", "")
            tooltip = tooltip.replace('"', '&quot;').replace("'", "&#39;")
            css = "res-tag res-know"
            tag = f'<span class="{css}" title="{tooltip}" style="cursor:help">{label}</span>'
        elif rt == "product":
            label = f'{rid}: {r.get("title", "")[:25]}'
            tooltip = r.get("title", "").replace('"', '&quot;').replace("'", "&#39;")
            uri = r.get("uri", "")
            css = "res-tag res-prod"
            if uri:
                tag = f'<a href="{uri}" target="_blank" class="{css}" title="{tooltip}" style="cursor:help;text-decoration:none;color:inherit">{label}</a>'
            else:
                tag = f'<span class="{css}" title="{tooltip}" style="cursor:help">{label}</span>'
        else:
            continue
        if label not in seen:
            seen.add(label)
            parts.append(tag)
    return " ".join(parts[:5]) if parts else "—"


def _tools_html(tool_path: list[str]) -> str:
    return " → ".join(f"<code>{t}</code>" for t in tool_path) if tool_path else "—"


def _tokens(r: Any) -> int:
    if r.iter_usages:
        return sum((iu.get("prompt_tokens", 0) or 0) + (iu.get("completion_tokens", 0) or 0) for iu in r.iter_usages)
    return (r.usage.get("prompt_tokens", 0) or 0) + (r.usage.get("completion_tokens", 0) or 0)


def _render_turns(turns: list[dict]) -> str:
    if not turns:
        return ""
    html = ""
    for t in turns:
        n, user, reply = t.get("turn", "?"), t.get("user", ""), t.get("reply", "")
        is_xfer = t.get("is_transfer", False)
        elapsed = t.get("elapsed", "")
        e_str = f" · {elapsed}s" if elapsed else ""
        html += f'<div class="turn turn-user"><div class="turn-label">👤 Turn {n}{e_str}</div>{user}</div>'
        css = "turn turn-transfer" if is_xfer else "turn turn-ai"
        tag = " 🔀 TRANSFER" if is_xfer else ""
        html += f'<div class="{css}"><div class="turn-label">🤖 AI{tag}</div>{reply[:500]}</div>'
    return html


# ── Build unified report ──


def build_unified_report(
    agent_name: str,
    env: str,
    faq_report: EvalReport | None,
    scenario_report: EvalReport | None,
    prompt_context: PromptContext | None = None,
    llm_insights: str = "",
    llm_recommendations: str = "",
) -> str:
    ts = _now()

    # Aggregate
    total_cases = total_pass = total_tokens = 0
    total_cost = 0.0
    total_rd: dict[str, int] = {"A": 0, "B": 0, "C": 0, "D": 0}
    for rpt in (faq_report, scenario_report):
        if not rpt:
            continue
        total_cases += rpt.total_cases
        total_pass += rpt.pass_count
        total_tokens += rpt.total_tokens
        total_cost += rpt.total_cost
        for k in total_rd:
            total_rd[k] += rpt.rating_distribution.get(k, 0)
    pass_pct = f"{total_pass / total_cases * 100:.0f}%" if total_cases else "0%"

    # ── Summary tab ──
    summary_tab = _build_summary_tab(faq_report, scenario_report, total_cases, total_pass, pass_pct, total_rd, total_tokens, total_cost, llm_insights, llm_recommendations)

    # ── FAQ tab ──
    faq_tab = _build_faq_tab(faq_report) if faq_report else '<p style="color:#94a3b8;padding:40px">未執行 FAQ 測試</p>'

    # ── Scenario tab ──
    scenario_tab = _build_scenario_tab(scenario_report) if scenario_report else '<p style="color:#94a3b8;padding:40px">未執行 Scenario 測試</p>'

    return f"""<!DOCTYPE html>
<html lang="zh-TW">
<head>
<meta charset="utf-8">
<title>{agent_name} — 品質測試報告</title>
<style>{_CSS}</style>
</head>
<body>
<div class="page">
  <div class="header">
    <h1>🧪 {agent_name} — 品質測試報告</h1>
    <div class="meta">環境：{env} | 時間：{ts} | 總題數：{total_cases} | 通過率：{pass_pct} | Tokens：{_fmt_num(total_tokens)} | 成本：${total_cost:.4f}</div>
  </div>
  <div class="tabs">
    <div class="tab active" data-tab="summary" onclick="switchTab('summary')">📊 總覽</div>
    {'<div class="tab" data-tab="faq" onclick="switchTab(&#39;faq&#39;)">📝 FAQ 測試 (' + str(faq_report.total_cases) + '題)</div>' if faq_report else ''}
    {'<div class="tab" data-tab="scenario" onclick="switchTab(&#39;scenario&#39;)">🎯 情境測試 (' + str(scenario_report.total_cases) + '題)</div>' if scenario_report else ''}
  </div>
  <div id="tab-summary" class="tab-content active">{summary_tab}</div>
  <div id="tab-faq" class="tab-content">{faq_tab}</div>
  <div id="tab-scenario" class="tab-content">{scenario_tab}</div>
</div>
<script>{_JS}</script>
</body>
</html>"""


def _build_summary_tab(faq, sc, total_cases, total_pass, pass_pct, total_rd, total_tokens, total_cost, insights, recs) -> str:
    html = ""

    # Stats
    html += '<div class="stats-row">'
    html += f'<div class="stat-card"><div class="num">{total_cases}</div><div class="label">總題數</div></div>'
    html += f'<div class="stat-card"><div class="num" style="color:#22c55e">{total_pass}</div><div class="label">通過</div></div>'
    html += f'<div class="stat-card"><div class="num" style="color:#22c55e">{total_rd["A"]}</div><div class="label">A</div></div>'
    html += f'<div class="stat-card"><div class="num" style="color:#3b82f6">{total_rd["B"]}</div><div class="label">B</div></div>'
    html += f'<div class="stat-card"><div class="num" style="color:#f59e0b">{total_rd["C"]}</div><div class="label">C</div></div>'
    html += f'<div class="stat-card"><div class="num" style="color:#ef4444">{total_rd["D"]}</div><div class="label">D</div></div>'
    html += '</div>'

    # Overview table
    html += '<div class="section">測試概覽</div>'
    html += '<table><tr><th>測試類型</th><th>題數</th><th>通過</th><th>通過率</th><th>A</th><th>B</th><th>C</th><th>D</th><th>Tokens</th><th>成本</th></tr>'
    for label, rpt in [("FAQ", faq), ("Scenario", sc)]:
        if not rpt:
            continue
        rd = rpt.rating_distribution
        pct = f"{rpt.pass_count / rpt.total_cases * 100:.0f}%" if rpt.total_cases else "0%"
        tab = "faq" if label == "FAQ" else "scenario"
        html += f'<tr><td><a class="jump-link" href="#" onclick="switchTab(\'{tab}\');return false">{label} →</a></td><td>{rpt.total_cases}</td><td>{rpt.pass_count}</td><td><b>{pct}</b></td>'
        html += f'<td style="color:#22c55e">{rd.get("A",0)}</td><td style="color:#3b82f6">{rd.get("B",0)}</td><td style="color:#f59e0b">{rd.get("C",0)}</td><td style="color:#ef4444">{rd.get("D",0)}</td>'
        html += f'<td>{_fmt_num(rpt.total_tokens)}</td><td>${rpt.total_cost:.4f}</td></tr>'
    html += '</table>'

    # Error summary
    errors: dict[str, dict] = {}
    for rpt in (faq, sc):
        if not rpt:
            continue
        for i, ev in enumerate(rpt.evaluations):
            if ev.rating not in ("C", "D") or ev.error_category in ("", "none"):
                continue
            cat = ev.error_category
            if cat not in errors:
                r = rpt.results[i] if i < len(rpt.results) else None
                errors[cat] = {"count": 0, "typical": r.message[:35] if r else "", "suggestion": ev.suggestion[:120]}
            errors[cat]["count"] += 1

    if errors:
        html += '<div class="section">主要問題</div><table><tr><th>錯誤類型</th><th>數量</th><th>典型案例</th><th>建議</th></tr>'
        for cat, info in sorted(errors.items(), key=lambda x: -x[1]["count"]):
            html += f'<tr><td><b>{cat}</b></td><td>{info["count"]}</td><td style="font-size:12px">{info["typical"]}</td><td style="font-size:12px">{info["suggestion"]}</td></tr>'
        html += '</table>'

    # Insights
    if insights:
        html += '<div class="section">🔍 測試洞察</div>'
        html += f'<div class="insight-box">{insights}</div>'

    # Recommendations
    if recs:
        html += '<div class="section">📝 建議優化項目</div>'
        html += f'<div class="rec-box">{recs}</div>'

    return html


def _build_faq_tab(report: EvalReport) -> str:
    html = ""
    rd = report.rating_distribution
    eval_map = {ev.index: ev for ev in report.evaluations}

    # Stats
    html += '<div class="stats-row">'
    html += f'<div class="stat-card"><div class="num">{report.total_cases}</div><div class="label">總題數</div></div>'
    html += f'<div class="stat-card"><div class="num" style="color:#22c55e">{rd.get("A",0)}</div><div class="label">A</div></div>'
    html += f'<div class="stat-card"><div class="num" style="color:#3b82f6">{rd.get("B",0)}</div><div class="label">B</div></div>'
    html += f'<div class="stat-card"><div class="num" style="color:#f59e0b">{rd.get("C",0)}</div><div class="label">C</div></div>'
    html += f'<div class="stat-card"><div class="num" style="color:#ef4444">{rd.get("D",0)}</div><div class="label">D</div></div>'
    html += f'<div class="stat-card"><div class="num">{_fmt_num(report.total_tokens)}</div><div class="label">Tokens</div></div>'
    html += '</div>'

    # Table — click row to expand detail below
    html += '<table><tr><th style="width:30px">#</th><th>Q</th><th>A（摘要）</th><th style="width:50px">評級</th><th style="width:50px">耗時</th><th>評語</th></tr>'
    for i, r in enumerate(report.results):
        ev = eval_map.get(i)
        rating = ev.rating if ev else "?"
        comment = (ev.comment if ev else "")[:120]
        reply_short = r.reply[:100] + ("..." if len(r.reply) > 100 else "")
        res = _resources_html(r.resources)

        detail = f'<div class="detail-content">'
        detail += f'<b>完整回覆：</b><br>{r.reply[:500]}<br><br>'
        detail += f'<b>參考資料：</b>{res}<br>'
        detail += f'<b>工具：</b>{_tools_html(r.tool_path)}<br>'
        detail += f'<b>Tokens：</b>{_fmt_num(_tokens(r))}<br>'
        detail += f'<b>完整評語：</b>{ev.comment if ev else ""}'
        detail += '</div>'

        html += f'<tr id="faq-{i+1}" class="expandable-row" onclick="toggleDetail(\'faq-detail-{i+1}\')"><td>{i+1}</td><td style="max-width:220px">{r.message}</td>'
        html += f'<td style="max-width:250px;font-size:12px">{reply_short}</td>'
        html += f'<td>{_badge(rating)}</td><td style="text-align:right">{r.elapsed_sec}s</td>'
        html += f'<td style="font-size:12px;max-width:220px">{comment}</td></tr>'
        html += f'<tr id="faq-detail-{i+1}" class="detail-row" style="display:none"><td colspan="6">{detail}</td></tr>'
    html += '</table>'

    # B-rating Agent Perspective
    b_cases = [(i, r, eval_map[i]) for i, r in enumerate(report.results) if eval_map.get(i) and eval_map[i].rating == "B" and eval_map[i].agent_perspective]
    if b_cases:
        html += '<div class="section">B 評級 — Agent 觀點</div>'
        for i, r, ev in b_cases:
            html += f'<div class="card card-yellow"><b><a class="jump-link" href="#faq-{i+1}">#{i+1}</a></b> {r.message[:50]}<br><span style="font-size:12px">{ev.agent_perspective[:250]}</span></div>'

    # C/D errors
    cd = [(i, r, eval_map[i]) for i, r in enumerate(report.results) if eval_map.get(i) and eval_map[i].rating in ("C", "D")]
    if cd:
        html += '<div class="section">錯誤分析與建議</div>'
        for i, r, ev in cd:
            html += f'<div class="card card-red"><b><a class="jump-link" href="#faq-{i+1}">#{i+1}</a> [{ev.error_category}]</b> {_badge(ev.rating)} {r.message[:50]}<br><span style="font-size:12px">{ev.suggestion[:250]}</span></div>'

    return html


def _build_scenario_tab(report: EvalReport) -> str:
    html = ""
    rd = report.rating_distribution
    eval_map = {ev.index: ev for ev in report.evaluations}
    multi_count = sum(1 for r in report.results if r.turns and len(r.turns) > 1)

    # Stats
    html += '<div class="stats-row">'
    html += f'<div class="stat-card"><div class="num">{report.total_cases}</div><div class="label">總題數</div></div>'
    html += f'<div class="stat-card"><div class="num">{multi_count}</div><div class="label">多輪</div></div>'
    html += f'<div class="stat-card"><div class="num" style="color:#22c55e">{rd.get("A",0)}</div><div class="label">A</div></div>'
    html += f'<div class="stat-card"><div class="num" style="color:#3b82f6">{rd.get("B",0)}</div><div class="label">B</div></div>'
    html += f'<div class="stat-card"><div class="num" style="color:#f59e0b">{rd.get("C",0)}</div><div class="label">C</div></div>'
    html += f'<div class="stat-card"><div class="num" style="color:#ef4444">{rd.get("D",0)}</div><div class="label">D</div></div>'
    html += '</div>'

    # Table — click row to expand
    html += '<table><tr><th style="width:30px">#</th><th>Q（使用者訊息）</th><th>場景</th><th>評級</th><th>輪數</th><th>測試路徑</th><th>耗時</th></tr>'
    for i, r in enumerate(report.results):
        ev = eval_map.get(i)
        rating = ev.rating if ev else "?"
        comment = (ev.comment if ev else "")[:200]
        tokens = _tokens(r)
        has_turns = r.turns and len(r.turns) > 1
        branch = r.branch_path or "—"
        turn_count = len(r.turns) if r.turns else 1

        detail = f'<div class="detail-content">'
        detail += f'<b>A：</b><br>{r.reply[:500]}{"..." if len(r.reply) > 500 else ""}<br><br>'
        detail += f'<b>工具：</b>{_tools_html(r.tool_path)}<br>'
        detail += f'<b>參考資料：</b>{_resources_html(r.resources)}<br>'
        detail += f'<b>Tokens：</b>{_fmt_num(tokens)}<br>'
        detail += f'<b>評語：</b>{comment}'
        if has_turns:
            detail += '<br><br><b>對話紀錄：</b>' + _render_turns(r.turns)
        detail += '</div>'

        html += f'<tr id="sc-{i+1}" class="expandable-row" onclick="toggleDetail(\'sc-detail-{i+1}\')">'
        html += f'<td>{i+1}</td><td>{r.message}</td>'
        html += f'<td><code style="font-size:11px">{r.triggered_scenario or r.scenario}</code></td>'
        html += f'<td>{_badge(rating)}</td><td style="text-align:center">{turn_count}</td>'
        html += f'<td style="font-size:12px">{branch}</td><td style="text-align:right">{r.elapsed_sec}s</td></tr>'
        html += f'<tr id="sc-detail-{i+1}" class="detail-row" style="display:none"><td colspan="7">{detail}</td></tr>'
    html += '</table>'

    # B-rating
    b_cases = [(i, r, eval_map[i]) for i, r in enumerate(report.results) if eval_map.get(i) and eval_map[i].rating == "B" and eval_map[i].agent_perspective]
    if b_cases:
        html += '<div class="section">B 評級 — Agent 觀點</div>'
        for i, r, ev in b_cases:
            html += f'<div class="card card-yellow"><b><a class="jump-link" href="#sc-{i+1}">#{i+1}</a></b> {r.message[:50]}<br><span style="font-size:12px">{ev.agent_perspective[:250]}</span></div>'

    # C/D
    cd = [(i, r, eval_map[i]) for i, r in enumerate(report.results) if eval_map.get(i) and eval_map[i].rating in ("C", "D")]
    if cd:
        html += '<div class="section">錯誤分析與建議</div>'
        for i, r, ev in cd:
            html += f'<div class="card card-red"><b><a class="jump-link" href="#sc-{i+1}">#{i+1}</a> [{ev.error_category}]</b> {_badge(ev.rating)} {r.message[:50]}<br><span style="font-size:12px">{ev.suggestion[:250]}</span></div>'

    return html

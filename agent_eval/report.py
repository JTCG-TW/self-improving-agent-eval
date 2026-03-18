"""Report generators for Agent Quality Testing System.

Produces three Markdown reports: FAQ report, Scenario report, and Summary.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from .models import EvalReport, Evaluation, PromptContext, TestResult


def _fmt_num(n: int | float) -> str:
    """Format number with thousands separator."""
    if isinstance(n, float):
        return f"{n:,.1f}"
    return f"{n:,}"


def _fmt_cost(cost: float) -> str:
    """Format cost as $X.XXXX."""
    return f"${cost:.4f}"


def _fmt_time(sec: float) -> str:
    """Format elapsed time as X.Xs."""
    return f"{sec:.1f}s"


def _truncate(text: str, max_len: int = 50) -> str:
    """Truncate text to max_len, append '...' if truncated."""
    text = text.replace("\n", " ").strip()
    if len(text) <= max_len:
        return text
    return text[: max_len - 3] + "..."


def _aggregate_tokens(result: TestResult) -> dict[str, int]:
    """Aggregate tokens: prefer iter_usages, fallback to usage."""
    input_tokens = 0
    output_tokens = 0
    cached_tokens = 0
    if result.iter_usages:
        for iu in result.iter_usages:
            input_tokens += iu.get("prompt_tokens", 0) or 0
            output_tokens += iu.get("completion_tokens", 0) or 0
            cached_tokens += iu.get("cached_tokens", 0) or 0
    else:
        input_tokens = result.usage.get("prompt_tokens", 0) or 0
        output_tokens = result.usage.get("completion_tokens", 0) or 0
        cached_tokens = (result.usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0) or 0
    total = input_tokens + output_tokens
    return {
        "input": input_tokens,
        "output": output_tokens,
        "cached": cached_tokens,
        "total": total,
    }


def _tokens_str(tokens: dict[str, int]) -> str:
    """Format tokens as 'total (prompt: X / completion: Y / cached: Z)'."""
    return (
        f"{_fmt_num(tokens['total'])} "
        f"(prompt: {_fmt_num(tokens['input'])} / "
        f"completion: {_fmt_num(tokens['output'])} / "
        f"cached: {_fmt_num(tokens['cached'])})"
    )


def _format_tool_path(tool_path: list[str]) -> str:
    """Format tool path as 'a -> b -> c'."""
    if not tool_path:
        return "\u2014"
    return " \u2192 ".join(tool_path)


def _format_resources(resources: list[dict[str, Any]]) -> str:
    """Format resources list — show knowledge/product IDs and titles."""
    if not resources:
        return "\u2014"
    parts: list[str] = []
    for r in resources:
        rtype = r.get("type", "")
        rid = r.get("id", "")
        if rtype == "knowledge":
            q = r.get("question", "")
            label = f"[知識庫] {q}" if q else f"[知識庫] {rid}"
            if rid:
                label += f" ({rid})"
            parts.append(label)
        elif rtype == "product":
            title = r.get("title", "")
            label = f"[產品] {title}" if title else f"[產品] {rid}"
            if rid:
                label += f" ({rid})"
            parts.append(label)
        elif rtype in ("knowledges_source", "products_source", "links_source"):
            name = r.get("name", r.get("title", rid))
            parts.append(f"[{rtype}] {name}")
        else:
            name = r.get("name", r.get("title", ""))
            if name:
                parts.append(f"{name} ({rid})" if rid else name)
    # Deduplicate while preserving order
    seen: set[str] = set()
    unique: list[str] = []
    for p in parts:
        if p not in seen:
            seen.add(p)
            unique.append(p)
    return ", ".join(unique) if unique else "\u2014"


def _is_multi_turn(result: TestResult) -> bool:
    """Check if a test result is multi-turn."""
    return bool(result.turns) and len(result.turns) > 1


def _pass_rate(pass_count: int, total: int) -> str:
    """Calculate and format pass rate."""
    if total == 0:
        return "0%"
    return f"{pass_count / total * 100:.0f}%"


def _avg_elapsed(total_elapsed: float, total_cases: int) -> str:
    """Calculate average elapsed time."""
    if total_cases == 0:
        return "0.0s"
    return _fmt_time(total_elapsed / total_cases)


def _get_eval(evals: list[Evaluation], idx: int) -> Evaluation | None:
    """Get evaluation by index."""
    for e in evals:
        if e.index == idx:
            return e
    return None


def _now_str() -> str:
    """Current timestamp string."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


# ---------------------------------------------------------------------------
# FAQ Report
# ---------------------------------------------------------------------------


def build_faq_report(report: EvalReport, prompt_context: PromptContext | None = None) -> str:
    """Generate FAQ test report markdown."""
    lines: list[str] = []
    ts = _now_str()
    faq_count = len({r.expect for r in report.results if r.expect})
    rd = report.rating_distribution

    # --- 1. Title + metadata ---
    lines.append(f"# {report.agent_name} \u2014 FAQ \u6e2c\u8a66\u5831\u544a\n")
    lines.append(
        f"> \u74b0\u5883\uff1a{report.env} | \u6642\u9593\uff1a{ts} | "
        f"FAQ \u6578\uff1a{faq_count} | \u984c\u6578\uff1a{report.total_cases}"
    )
    lines.append(
        f"> \u7e3d\u8017\u6642\uff1a{_fmt_time(report.total_elapsed_sec)} | "
        f"\u7e3d tokens\uff1a{_fmt_num(report.total_tokens)} | "
        f"\u9810\u4f30\u6210\u672c\uff1a{_fmt_cost(report.total_cost)}"
    )
    lines.append("")

    # --- 2. Statistics table ---
    lines.append("## \u7d71\u8a08\n")
    lines.append("| \u984c\u6578 | \u901a\u904e | \u901a\u904e\u7387 | A | B | C | D | \u5e73\u5747\u8017\u6642 | \u7e3d Tokens |")
    lines.append("|------|------|--------|---|---|---|---|---------|-----------|")
    lines.append(
        f"| {report.total_cases} "
        f"| {report.pass_count} "
        f"| {_pass_rate(report.pass_count, report.total_cases)} "
        f"| {rd.get('A', 0)} "
        f"| {rd.get('B', 0)} "
        f"| {rd.get('C', 0)} "
        f"| {rd.get('D', 0)} "
        f"| {_avg_elapsed(report.total_elapsed_sec, report.total_cases)} "
        f"| {_fmt_num(report.total_tokens)} |"
    )
    lines.append("")

    # --- 3. Quick summary table ---
    lines.append("## \u9010\u984c\u7d50\u679c\n")
    lines.append("| # | Q | A\uff08\u6458\u8981\uff09 | Scenario | Tool | Resource | \u8a55\u7d1a | \u8017\u6642 | Tokens | \u8a55\u8a9e |")
    lines.append("|---|---|-----------|----------|------|----------|------|------|--------|------|")
    for i, result in enumerate(report.results):
        ev = _get_eval(report.evaluations, i)
        tokens = _aggregate_tokens(result)
        rating = ev.rating if ev else "?"
        comment = _truncate(ev.comment, 30) if ev else ""
        lines.append(
            f"| {i + 1} "
            f"| {_truncate(result.message, 30)} "
            f"| {_truncate(result.reply, 50)} "
            f"| {result.triggered_scenario or result.scenario} "
            f"| {_format_tool_path(result.tool_path)} "
            f"| {_truncate(_format_resources(result.resources), 30)} "
            f"| {rating} "
            f"| {_fmt_time(result.elapsed_sec)} "
            f"| {_fmt_num(tokens['total'])} "
            f"| {comment} |"
        )
    lines.append("")

    # --- 4. Per-case detail ---
    lines.append("## \u9010\u984c\u8a73\u7d30\n")
    for i, result in enumerate(report.results):
        ev = _get_eval(report.evaluations, i)
        tokens = _aggregate_tokens(result)
        rating = ev.rating if ev else "?"
        comment = ev.comment if ev else ""

        lines.append(f"### [#{i + 1}] Q: {result.message}\n")
        lines.append("| \u9805\u76ee     | \u5167\u5bb9 |")
        lines.append("|----------|------|")
        lines.append(f"| Q        | {result.message} |")
        lines.append(f"| A        | {result.reply} |")
        lines.append(f"| Expect   | {result.expect} |")
        lines.append(f"| Scenario | {result.triggered_scenario or result.scenario} |")
        lines.append(f"| Tool     | {_format_tool_path(result.tool_path)} |")
        lines.append(f"| Resource | {_format_resources(result.resources)} |")
        lines.append(f"| \u8a55\u7d1a     | {rating} |")
        lines.append(f"| \u8017\u6642     | {_fmt_time(result.elapsed_sec)} |")
        lines.append(f"| Tokens   | {_tokens_str(tokens)} |")
        lines.append(f"| \u8a55\u8a9e     | {comment} |")
        lines.append("\n---\n")

    # --- 5. B-rating Agent Perspective ---
    b_cases = [
        (i, r, _get_eval(report.evaluations, i))
        for i, r in enumerate(report.results)
        if _get_eval(report.evaluations, i) and _get_eval(report.evaluations, i).rating == "B"  # type: ignore[union-attr]
    ]
    lines.append("## B \u8a55\u7d1a \u2014 Agent \u89c0\u9ede\u5206\u6790\n")
    if b_cases:
        lines.append("| # | Q | \u8a55\u8a9e | Agent \u89c0\u9ede\uff08\u70ba\u4f55\u672a\u9054 A\uff09 |")
        lines.append("|---|---|------|------------------------|")
        for idx, result, ev in b_cases:
            lines.append(
                f"| {idx + 1} "
                f"| {_truncate(result.message, 30)} "
                f"| {_truncate(ev.comment, 40)} "  # type: ignore[union-attr]
                f"| {ev.agent_perspective} |"  # type: ignore[union-attr]
            )
    else:
        lines.append("\uff08\u7121 B \u8a55\u7d1a\u6848\u4f8b\uff09")
    lines.append("")

    # --- 6. Error Analysis & Suggestions (C/D only) ---
    cd_cases = [
        (i, r, _get_eval(report.evaluations, i))
        for i, r in enumerate(report.results)
        if _get_eval(report.evaluations, i) and _get_eval(report.evaluations, i).rating in ("C", "D")  # type: ignore[union-attr]
    ]
    lines.append("## \u932f\u8aa4\u5206\u6790\u8207\u5efa\u8b70\n")
    if cd_cases:
        lines.append("| # | Q | \u8a55\u7d1a | \u932f\u8aa4\u985e\u578b | \u5efa\u8b70 |")
        lines.append("|---|---|------|---------|------|")
        for idx, result, ev in cd_cases:
            lines.append(
                f"| {idx + 1} "
                f"| {_truncate(result.message, 30)} "
                f"| {ev.rating} "  # type: ignore[union-attr]
                f"| {ev.error_category} "  # type: ignore[union-attr]
                f"| {ev.suggestion} |"  # type: ignore[union-attr]
            )
    else:
        lines.append("\uff08\u7121 C/D \u8a55\u7d1a\u6848\u4f8b\uff09")
    lines.append("")

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Scenario Report
# ---------------------------------------------------------------------------


def build_scenario_report(report: EvalReport, prompt_context: PromptContext | None = None) -> str:
    """Generate Scenario test report markdown."""
    lines: list[str] = []
    ts = _now_str()
    scenario_count = len({r.scenario for r in report.results})
    multi_turn_count = sum(1 for r in report.results if _is_multi_turn(r))
    rd = report.rating_distribution

    # --- 1. Title + metadata ---
    lines.append(f"# {report.agent_name} \u2014 Scenario \u6e2c\u8a66\u5831\u544a\n")
    lines.append(
        f"> \u74b0\u5883\uff1a{report.env} | \u6642\u9593\uff1a{ts} | "
        f"\u5834\u666f\u6578\uff1a{scenario_count} | \u984c\u6578\uff1a{report.total_cases}"
        f"\uff08\u542b\u591a\u8f2a {multi_turn_count} \u984c\uff09"
    )
    lines.append(
        f"> \u7e3d\u8017\u6642\uff1a{_fmt_time(report.total_elapsed_sec)} | "
        f"\u7e3d tokens\uff1a{_fmt_num(report.total_tokens)} | "
        f"\u9810\u4f30\u6210\u672c\uff1a{_fmt_cost(report.total_cost)}"
    )
    lines.append("")

    # --- 2. Statistics table ---
    lines.append("## \u7d71\u8a08\n")
    lines.append("| \u984c\u6578 | \u901a\u904e | \u901a\u904e\u7387 | A | B | C | D | \u591a\u8f2a | \u5e73\u5747\u8017\u6642 | \u7e3d Tokens |")
    lines.append("|------|------|--------|---|---|---|---|------|---------|-----------|")
    lines.append(
        f"| {report.total_cases} "
        f"| {report.pass_count} "
        f"| {_pass_rate(report.pass_count, report.total_cases)} "
        f"| {rd.get('A', 0)} "
        f"| {rd.get('B', 0)} "
        f"| {rd.get('C', 0)} "
        f"| {rd.get('D', 0)} "
        f"| {multi_turn_count} "
        f"| {_avg_elapsed(report.total_elapsed_sec, report.total_cases)} "
        f"| {_fmt_num(report.total_tokens)} |"
    )
    lines.append("")

    # --- 3. Quick summary table ---
    lines.append("## \u9010\u984c\u7d50\u679c\n")
    lines.append("| # | Q | A\uff08\u6458\u8981\uff09 | Scenario | Tool | Resource | \u8a55\u7d1a | Turns | \u8017\u6642 | Tokens | Branch Path | \u8a55\u8a9e |")
    lines.append("|---|---|-----------|----------|------|----------|------|-------|------|--------|-------------|------|")
    for i, result in enumerate(report.results):
        ev = _get_eval(report.evaluations, i)
        tokens = _aggregate_tokens(result)
        rating = ev.rating if ev else "?"
        comment = _truncate(ev.comment, 30) if ev else ""
        turns = len(result.turns) if result.turns else 1
        branch = result.branch_path or "\u2014"
        lines.append(
            f"| {i + 1} "
            f"| {_truncate(result.message, 30)} "
            f"| {_truncate(result.reply, 50)} "
            f"| {result.triggered_scenario or result.scenario} "
            f"| {_format_tool_path(result.tool_path)} "
            f"| {_truncate(_format_resources(result.resources), 30)} "
            f"| {rating} "
            f"| {turns} "
            f"| {_fmt_time(result.elapsed_sec)} "
            f"| {_fmt_num(tokens['total'])} "
            f"| {branch} "
            f"| {comment} |"
        )
    lines.append("")

    # --- 4. Per-case detail ---
    lines.append("## \u9010\u984c\u8a73\u7d30\n")
    for i, result in enumerate(report.results):
        ev = _get_eval(report.evaluations, i)
        tokens = _aggregate_tokens(result)
        rating = ev.rating if ev else "?"
        comment = ev.comment if ev else ""
        multi = _is_multi_turn(result)

        scenario_label = result.triggered_scenario or result.scenario
        header = f"### [#{i + 1}] Q: {result.message}"
        if scenario_label:
            header += f" [{scenario_label}"
            if result.branch_path:
                header += f" \u00b7 {result.branch_path}"
            header += "]"
        lines.append(header + "\n")

        lines.append("| \u9805\u76ee       | \u5167\u5bb9 |")
        lines.append("|------------|------|")
        lines.append(f"| Q          | {result.message} |")
        if result.branch_path:
            lines.append(f"| Branch Path| {result.branch_path} |")
        lines.append(f"| Scenario   | {scenario_label} |")
        lines.append(f"| Tool       | {_format_tool_path(result.tool_path)} |")
        if not multi:
            lines.append(f"| A          | {result.reply} |")
            lines.append(f"| Expect     | {result.expect} |")
            lines.append(f"| Resource   | {_format_resources(result.resources)} |")
        lines.append(f"| \u8a55\u7d1a       | {rating} |")
        if multi:
            turns_count = len(result.turns)
            lines.append(f"| \u7e3d\u8017\u6642     | {_fmt_time(result.elapsed_sec)} ({turns_count} turns) |")
        else:
            lines.append(f"| \u8017\u6642       | {_fmt_time(result.elapsed_sec)} |")
        lines.append(f"| \u7e3d Tokens  | {_tokens_str(tokens)} |")

        # Multi-turn: show turn table
        if multi:
            lines.append("")
            lines.append("| Turn | User | AI | \u8017\u6642 | Transfer |")
            lines.append("|------|------|----|------|----------|")
            for turn in result.turns:
                turn_num = turn.get("turn", "")
                user_msg = turn.get("user", "")
                ai_reply = turn.get("reply", "")
                t_elapsed = _fmt_time(turn.get("elapsed_sec", 0)) if turn.get("elapsed_sec") else "\u2014"
                is_transfer = turn.get("is_transfer", False) or turn.get("is_switch_to_agent", False)
                transfer_str = "TRANSFER" if is_transfer else "\u2014"
                lines.append(
                    f"| {turn_num} "
                    f"| {_truncate(user_msg, 40)} "
                    f"| {_truncate(ai_reply, 50)} "
                    f"| {t_elapsed} "
                    f"| {transfer_str} |"
                )

        lines.append(f"\n| \u8a55\u8a9e | {comment} |")
        lines.append("\n---\n")

    # --- 5. B-rating Agent Perspective ---
    b_cases = [
        (i, r, _get_eval(report.evaluations, i))
        for i, r in enumerate(report.results)
        if _get_eval(report.evaluations, i) and _get_eval(report.evaluations, i).rating == "B"  # type: ignore[union-attr]
    ]
    lines.append("## B \u8a55\u7d1a \u2014 Agent \u89c0\u9ede\u5206\u6790\n")
    if b_cases:
        lines.append("| # | Q | \u8a55\u8a9e | Agent \u89c0\u9ede\uff08\u70ba\u4f55\u672a\u9054 A\uff09 |")
        lines.append("|---|---|------|------------------------|")
        for idx, result, ev in b_cases:
            lines.append(
                f"| {idx + 1} "
                f"| {_truncate(result.message, 30)} "
                f"| {_truncate(ev.comment, 40)} "  # type: ignore[union-attr]
                f"| {ev.agent_perspective} |"  # type: ignore[union-attr]
            )
    else:
        lines.append("\uff08\u7121 B \u8a55\u7d1a\u6848\u4f8b\uff09")
    lines.append("")

    # --- 6. Error Analysis (C/D only, with Branch Path column) ---
    cd_cases = [
        (i, r, _get_eval(report.evaluations, i))
        for i, r in enumerate(report.results)
        if _get_eval(report.evaluations, i) and _get_eval(report.evaluations, i).rating in ("C", "D")  # type: ignore[union-attr]
    ]
    lines.append("## \u932f\u8aa4\u5206\u6790\u8207\u5efa\u8b70\n")
    if cd_cases:
        lines.append("| # | Q | \u8a55\u7d1a | \u932f\u8aa4\u985e\u578b | Branch Path | \u5efa\u8b70 |")
        lines.append("|---|---|------|---------|-------------|------|")
        for idx, result, ev in cd_cases:
            branch = result.branch_path or "\u2014"
            lines.append(
                f"| {idx + 1} "
                f"| {_truncate(result.message, 30)} "
                f"| {ev.rating} "  # type: ignore[union-attr]
                f"| {ev.error_category} "  # type: ignore[union-attr]
                f"| {branch} "
                f"| {ev.suggestion} |"  # type: ignore[union-attr]
            )
    else:
        lines.append("\uff08\u7121 C/D \u8a55\u7d1a\u6848\u4f8b\uff09")
    lines.append("")

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------


def build_summary(
    agent_name: str,
    env: str,
    faq_report: EvalReport | None,
    scenario_report: EvalReport | None,
) -> str:
    """Generate summary report markdown."""
    lines: list[str] = []
    ts = _now_str()

    # Aggregate totals
    total_elapsed = 0.0
    total_tokens = 0
    total_cost = 0.0
    total_cases = 0
    total_pass = 0
    total_rd: dict[str, int] = {"A": 0, "B": 0, "C": 0, "D": 0}

    for rpt in (faq_report, scenario_report):
        if rpt is None:
            continue
        total_elapsed += rpt.total_elapsed_sec
        total_tokens += rpt.total_tokens
        total_cost += rpt.total_cost
        total_cases += rpt.total_cases
        total_pass += rpt.pass_count
        for k in ("A", "B", "C", "D"):
            total_rd[k] += rpt.rating_distribution.get(k, 0)

    # --- 1. Title + metadata ---
    lines.append(f"# {agent_name} \u2014 \u6e2c\u8a66\u7e3d\u89bd\n")
    lines.append(f"> \u74b0\u5883\uff1a{env} | \u6642\u9593\uff1a{ts}")
    lines.append(
        f"> \u7e3d\u8017\u6642\uff1a{_fmt_time(total_elapsed)} | "
        f"\u7e3d Tokens\uff1a{_fmt_num(total_tokens)} | "
        f"\u9810\u4f30\u6210\u672c\uff1a{_fmt_cost(total_cost)}"
    )
    lines.append("")

    # --- 2. Overview table ---
    lines.append("## \u7e3d\u89bd\n")
    lines.append("| \u6e2c\u8a66\u985e\u578b   | \u984c\u6578 | \u901a\u904e | \u901a\u904e\u7387 | A  | B  | C | D | \u5e73\u5747\u8017\u6642 | Tokens   | \u6210\u672c     |")
    lines.append("|-----------|------|------|--------|----|----|---|---|---------|----------|---------|")

    def _overview_row(label: str, rpt: EvalReport | None) -> str:
        if rpt is None:
            return f"| {label} | 0 | 0 | 0% | 0 | 0 | 0 | 0 | \u2014 | 0 | $0.0000 |"
        rd = rpt.rating_distribution
        return (
            f"| {label} "
            f"| {rpt.total_cases} "
            f"| {rpt.pass_count} "
            f"| {_pass_rate(rpt.pass_count, rpt.total_cases)} "
            f"| {rd.get('A', 0)} "
            f"| {rd.get('B', 0)} "
            f"| {rd.get('C', 0)} "
            f"| {rd.get('D', 0)} "
            f"| {_avg_elapsed(rpt.total_elapsed_sec, rpt.total_cases)} "
            f"| {_fmt_num(rpt.total_tokens)} "
            f"| {_fmt_cost(rpt.total_cost)} |"
        )

    if faq_report:
        lines.append(_overview_row("FAQ", faq_report))
    if scenario_report:
        lines.append(_overview_row("Scenario", scenario_report))
    lines.append(
        f"| **\u5408\u8a08** "
        f"| {total_cases} "
        f"| {total_pass} "
        f"| {_pass_rate(total_pass, total_cases)} "
        f"| {total_rd['A']} "
        f"| {total_rd['B']} "
        f"| {total_rd['C']} "
        f"| {total_rd['D']} "
        f"| {_avg_elapsed(total_elapsed, total_cases)} "
        f"| {_fmt_num(total_tokens)} "
        f"| {_fmt_cost(total_cost)} |"
    )
    lines.append("")

    # --- 3. Main Problems table ---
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
                result = rpt.results[i] if i < len(rpt.results) else None
                error_counts[cat] = {
                    "count": 0,
                    "typical": _truncate(result.message, 30) if result else "",
                    "suggestion": ev.suggestion,
                }
            error_counts[cat]["count"] += 1

    lines.append("## \u4e3b\u8981\u554f\u984c\n")
    if error_counts:
        lines.append("| \u932f\u8aa4\u985e\u578b | \u6578\u91cf | \u5178\u578b\u6848\u4f8b | \u5efa\u8b70 |")
        lines.append("|---------|------|---------|------|")
        for cat, info in sorted(error_counts.items(), key=lambda x: x[1]["count"], reverse=True):
            lines.append(
                f"| {cat} | {info['count']} | {info['typical']} | {info['suggestion']} |"
            )
    else:
        lines.append("\uff08\u7121 C/D \u8a55\u7d1a\u6848\u4f8b\uff09")
    lines.append("")

    # --- 4. Multi-turn Branch Coverage table ---
    lines.append("## \u591a\u8f2a\u5206\u652f\u8986\u84cb\u7387\n")
    if scenario_report:
        # Group multi-turn results by scenario
        scenario_branches: dict[str, dict[str, Any]] = {}
        for i, result in enumerate(scenario_report.results):
            if not _is_multi_turn(result):
                continue
            sc = result.scenario
            if sc not in scenario_branches:
                scenario_branches[sc] = {"total": 0, "covered": 0, "passed": 0}
            scenario_branches[sc]["total"] += 1
            scenario_branches[sc]["covered"] += 1
            ev = _get_eval(scenario_report.evaluations, i)
            if ev and ev.rating in ("A", "B"):
                scenario_branches[sc]["passed"] += 1

        if scenario_branches:
            lines.append("| Scenario | \u7e3d\u5206\u652f\u6578 | \u5df2\u8986\u84cb | \u901a\u904e | \u8986\u84cb\u7387 |")
            lines.append("|----------|---------|--------|------|--------|")
            for sc, info in scenario_branches.items():
                coverage = f"{info['covered'] / info['total'] * 100:.0f}%" if info["total"] else "0%"
                lines.append(
                    f"| {sc} | {info['total']} | {info['covered']} | {info['passed']} | {coverage} |"
                )
        else:
            lines.append("\uff08\u7121\u591a\u8f2a\u6e2c\u8a66\u6848\u4f8b\uff09")
    else:
        lines.append("\uff08\u7121 Scenario \u6e2c\u8a66\uff09")
    lines.append("")

    # --- 5. Optimization Recommendations ---
    lines.append("## 建議優化項目\n")
    recommendations: dict[str, list[str]] = {}
    for rpt in (faq_report, scenario_report):
        if rpt is None:
            continue
        for ev in rpt.evaluations:
            if ev.rating in ("C", "D") and ev.suggestion:
                cat = ev.error_category or "general"
                recommendations.setdefault(cat, []).append(ev.suggestion)
            elif ev.rating == "B" and ev.agent_perspective:
                recommendations.setdefault("minor_improvements", []).append(ev.agent_perspective)

    if recommendations:
        idx = 1
        for cat, items in sorted(recommendations.items(), key=lambda x: -len(x[1])):
            seen: set[str] = set()
            for item in items:
                short = item[:200]
                if short in seen:
                    continue
                seen.add(short)
                priority = "🔴" if cat not in ("minor_improvements", "none") else "🟡"
                lines.append(f"{idx}. {priority} **[{cat}]** {item}")
                idx += 1
        lines.append("")
        lines.append(f"> 共 {idx - 1} 項建議（🔴 = C/D 必修 | 🟡 = B 可改善）")
    else:
        lines.append("（所有測試均通過，無需優化）")
    lines.append("")

    return "\n".join(lines)

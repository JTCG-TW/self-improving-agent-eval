"""
Agent Quality Testing System — single entry point.

Usage:
    from agent_eval.main import run_eval
    await run_eval(env="production", agent_id="xxx", test_type="all", email="pm@example.com")
"""

from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import msgspec

from agent_eval.brief_classifier import classify_brief
from agent_eval.db import NeptuneDB
from agent_eval.email import send_report_email
from agent_eval.evaluator import Evaluator
from agent_eval.generator import TestCaseGenerator
from agent_eval.json_utils import dumps as json_dumps
from agent_eval.llm_client import LLMClient
from agent_eval.models import EvalReport, Evaluation, TestResult
from agent_eval.prompt_rebuilder import PromptRebuilder
from agent_eval.report import build_faq_report, build_scenario_report, build_summary
from agent_eval.report_html import build_summary_html, build_test_report_html
from agent_eval.report_unified import build_unified_report
from agent_eval.runner import TestRunner

logger = logging.getLogger("agent_eval")

# ── Env-based DSN / host mapping ──

_ENV_CONFIG: dict[str, dict[str, str]] = {
    "production": {
        "dsn_env": "NEPTUNE_DB_DSN_PRODUCTION",
        "host_env": "NEPTUNE_API_HOST_PRODUCTION",
    },
    "staging": {
        "dsn_env": "NEPTUNE_DB_DSN_STAGING",
        "host_env": "NEPTUNE_API_HOST_STAGING",
    },
    "beta": {
        "dsn_env": "NEPTUNE_DB_DSN_BETA",
        "host_env": "NEPTUNE_API_HOST_BETA",
    },
}

RESULTS_DIR = Path("agent_eval/results")


def _ts() -> str:
    tz = timezone(timedelta(hours=8))
    return datetime.now(tz).strftime("%Y%m%d_%H%M%S")


def _resolve_env(env: str) -> tuple[str, str]:
    """Resolve DB DSN and API host from environment."""
    cfg = _ENV_CONFIG.get(env)
    if not cfg:
        # fallback: try generic env vars
        dsn = os.environ.get("NEPTUNE_DB_DSN", "")
        host = os.environ.get("NEPTUNE_API_HOST", "")
    else:
        dsn = os.environ.get(cfg["dsn_env"], os.environ.get("NEPTUNE_DB_DSN", ""))
        host = os.environ.get(cfg["host_env"], os.environ.get("NEPTUNE_API_HOST", ""))
    if not dsn:
        raise ValueError(f"DB DSN not found for env={env}. Set {cfg['dsn_env'] if cfg else 'NEPTUNE_DB_DSN'}.")
    if not host:
        raise ValueError(f"API host not found for env={env}. Set {cfg['host_env'] if cfg else 'NEPTUNE_API_HOST'}.")
    return dsn, host


# ── Pipeline helpers ──


def _build_eval_report(
    bot_id: str,
    agent_name: str,
    test_type: str,
    env: str,
    results: list[TestResult],
    evaluations: list[Evaluation],
) -> EvalReport:
    """Aggregate results + evaluations into EvalReport."""
    rating_dist: dict[str, int] = {}
    pass_count = 0
    total_elapsed = 0.0
    total_tokens = 0
    total_cost = 0.0

    for r, ev in zip(results, evaluations):
        rating_dist[ev.rating] = rating_dist.get(ev.rating, 0) + 1
        if ev.rating in {"A", "B"}:
            pass_count += 1
        total_elapsed += r.elapsed_sec
        # token aggregation: prefer iter_usages, fallback to usage
        if r.iter_usages:
            for iu in r.iter_usages:
                total_tokens += (iu.get("prompt_tokens", 0) or 0) + (iu.get("completion_tokens", 0) or 0)
        else:
            total_tokens += (r.usage.get("prompt_tokens", 0) or 0) + (r.usage.get("completion_tokens", 0) or 0)
        total_cost += r.usage.get("total_token_cost", 0) or 0

    return EvalReport(
        bot_id=bot_id,
        agent_name=agent_name,
        test_type=test_type,
        env=env,
        total_cases=len(results),
        pass_count=pass_count,
        rating_distribution=rating_dist,
        total_elapsed_sec=round(total_elapsed, 2),
        total_tokens=total_tokens,
        total_cost=round(total_cost, 6),
        results=results,
        evaluations=evaluations,
    )


def _save_json(data: Any, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, (list, dict)):
        path.write_text(json_dumps(data, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    else:
        path.write_bytes(msgspec.json.encode(data))


def _save_md(content: str, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


# ── LLM Insights ──

_INSIGHTS_PROMPT = """\
You are a QA lead reviewing the complete test results of AI agent "{agent_name}".
Analyze ALL evaluation data below and produce an overall insights report in {output_locale}.
When referring to the AI assistant, always use "AI Agent" — do NOT translate it as "代理".

## Evaluation Summary
{eval_summary}

## Your Task
Write a concise overall analysis (5-10 bullet points) covering:
1. Key patterns across all test cases (not just repeating individual evaluations)
2. Systemic issues that affect multiple cases (e.g. "agent consistently over-extends answers")
3. Root causes behind the ratings distribution
4. Whether certain error categories indicate configuration issues vs agent behavior issues
5. Priority recommendations — what single change would improve the most cases?
6. Any conflicts between evaluation strictness and real-world user experience
7. For B-rated cases: are the deductions fair, or is the standard too strict?

Be specific, reference case numbers, and distinguish between agent problems vs configuration/data problems.
Output plain text with bullet points (no markdown headers or formatting).
"""


async def _generate_insights(
    llm: LLMClient,
    faq_report: EvalReport | None,
    scenario_report: EvalReport | None,
    output_locale: str,
) -> str:
    """LLM-generated overall test insights."""
    parts: list[str] = []
    agent_name = ""
    for rpt in (faq_report, scenario_report):
        if rpt is None:
            continue
        agent_name = rpt.agent_name
        label = "FAQ" if rpt.test_type == "faq" else "Scenario"
        rd = rpt.rating_distribution
        parts.append(f"### {label}: {rpt.total_cases} cases, pass={rpt.pass_count} (A={rd.get('A',0)} B={rd.get('B',0)} C={rd.get('C',0)} D={rd.get('D',0)})")
        for i, ev in enumerate(rpt.evaluations):
            r = rpt.results[i] if i < len(rpt.results) else None
            q = r.message[:40] if r else "?"
            parts.append(f"  #{i+1} [{ev.rating}] {ev.error_category}: {ev.comment[:100]}")
            if ev.agent_perspective:
                parts.append(f"    Agent: {ev.agent_perspective[:100]}")

    if not parts:
        return ""

    try:
        prompt = _INSIGHTS_PROMPT.format(
            agent_name=agent_name,
            output_locale=output_locale,
            eval_summary="\n".join(parts),
        )
        resp = await llm.response_api(prompt, max_output_tokens=2048)
        return LLMClient.extract_text(resp).strip()
    except Exception as exc:
        logger.warning("Failed to generate insights: %s", exc)
        return ""


_RECOMMENDATIONS_PROMPT = """\
You are an AI agent optimization consultant. Based on the test evaluation data below,
produce actionable recommendations that the brand owner can directly implement, in {output_locale}.

Focus ONLY on things the user can edit/configure themselves:
1. 知識庫（Knowledge Base）— 哪些 FAQ 需要補充或修改？缺少哪些常見問題的回答？
2. Scenario response_rules — 哪條規則需要修改？給出修改前/後的具體文字
3. Scenario description — 哪個場景的描述需要更精確？
4. communication_style / prompt_elements — 溝通風格是否需要調整？
5. 回覆格式規範 — 是否需要限制回覆長度、禁止延伸回答？

Do NOT suggest code changes, architecture changes, or anything requiring engineering work.

IMPORTANT:
- Only suggest changes that are ACTUALLY EFFECTIVE within the user's control
- If a suggestion would conflict with the system prompt (which the user cannot edit), explain the limitation clearly:
  e.g. "此建議可能受限於系統層的 Information Integrity 規則，建議與工程團隊確認是否可調整"
- Do not suggest changes that the system prompt would override or contradict
- Prioritize high-impact changes that affect the most test cases

Organize recommendations by category using this exact format:

[ FAQ 知識庫 ]
- 具體建議（例：退貨流程說明不夠充足，建議補充退貨步驟知識）
- 具體建議

[ Scenario 場景設定 ]
- 具體建議（例：轉真人流程情境加入「情緒判斷」提示，高溫客戶可快速轉真人）
  修改建議：
  當客戶已有高溫情緒（例如：連續使用「!」「爛」「投訴」等字眼），
  應跳過基本資料收集步驟，直接轉接真人客服。

- 具體建議
  修改位置：response_rules 第 N 條
  修改前：xxx
  修改後：xxx

[ 溝通風格 ]
- 具體建議（如適用）

Each item must be specific and directly actionable.
Do NOT mention "PM" or any specific role — just state the action directly (e.g. "建議補充..." not "PM 可在...補充").
When referring to the AI assistant, always use "AI Agent" — do NOT translate it as "代理".

## Evaluation Summary
{eval_summary}
"""


async def _generate_recommendations(
    llm: LLMClient,
    faq_report: EvalReport | None,
    scenario_report: EvalReport | None,
    output_locale: str,
) -> str:
    """LLM-generated actionable recommendations for brand owner."""
    parts: list[str] = []
    for rpt in (faq_report, scenario_report):
        if rpt is None:
            continue
        label = "FAQ" if rpt.test_type == "faq" else "Scenario"
        rd = rpt.rating_distribution
        parts.append(f"### {label}: {rpt.total_cases} cases, A={rd.get('A', 0)} B={rd.get('B', 0)} C={rd.get('C', 0)} D={rd.get('D', 0)}")
        for i, ev in enumerate(rpt.evaluations):
            if ev.rating in ("A",):
                continue  # skip A, focus on improvement areas
            r = rpt.results[i] if i < len(rpt.results) else None
            q = r.message[:50] if r else "?"
            parts.append(f"  #{i+1} [{ev.rating}] {q}")
            parts.append(f"    Error: {ev.error_category}")
            parts.append(f"    Comment: {ev.comment[:150]}")
            if ev.suggestion:
                parts.append(f"    Suggestion: {ev.suggestion[:150]}")
            if ev.agent_perspective:
                parts.append(f"    Agent view: {ev.agent_perspective[:150]}")

    if not parts:
        return ""

    try:
        prompt = _RECOMMENDATIONS_PROMPT.format(
            output_locale=output_locale,
            eval_summary="\n".join(parts),
        )
        resp = await llm.response_api(prompt, max_output_tokens=2048)
        return LLMClient.extract_text(resp).strip()
    except Exception as exc:
        logger.warning("Failed to generate recommendations: %s", exc)
        return ""


# ── FAQ Pipeline ──


async def _faq_pipeline(
    db: NeptuneDB,
    llm: LLMClient,
    runner: TestRunner,
    bot_id: str,
    agent_name: str,
    env: str,
    output_locale: str,
    prompt_context,
    brief: dict | None = None,
    bot_config: dict | None = None,
) -> EvalReport | None:
    """FAQ pipeline: generate → test → evaluate → report."""
    logger.info("FAQ pipeline: fetching FAQ...")
    faq_list = await db.fetch_faq(bot_id)
    if not faq_list:
        logger.warning("No FAQ found for bot %s, skipping FAQ pipeline.", bot_id)
        return None

    logger.info("FAQ pipeline: %d FAQs found, generating test cases...", len(faq_list))
    generator = TestCaseGenerator(llm, output_locale=output_locale)
    gen_additions = (brief or {}).get("generator_additions", "")
    cases = await generator.from_faq(faq_list, per_answer=3, extra_instructions=gen_additions)
    logger.info("FAQ pipeline: %d test cases generated, running tests...", len(cases))

    results = await runner.run_batch(cases, bot_id)
    ts = _ts()
    out_dir = RESULTS_DIR / bot_id
    _save_json([msgspec.structs.asdict(r) for r in results], out_dir / f"raw_faq_{ts}.json")
    logger.info("FAQ pipeline: tests done, evaluating...")

    evaluator = Evaluator(llm, output_locale=output_locale)
    evaluations = await evaluator.evaluate_faq(results, prompt_context, agent_name, bot_config=bot_config)
    _save_json([msgspec.structs.asdict(e) for e in evaluations], out_dir / f"eval_faq_{ts}.json")

    report = _build_eval_report(bot_id, agent_name, "faq", env, results, evaluations)
    report_md = build_faq_report(report, prompt_context)
    _save_md(report_md, out_dir / f"faq_report_{ts}.md")
    logger.info("FAQ pipeline: done. Pass rate: %d/%d", report.pass_count, report.total_cases)
    return report


# ── Scenario Pipeline ──


async def _scenario_pipeline(
    db: NeptuneDB,
    llm: LLMClient,
    runner: TestRunner,
    bot_id: str,
    agent_name: str,
    env: str,
    output_locale: str,
    prompt_context,
    brief: dict | None = None,
    bot_config: dict | None = None,
) -> EvalReport | None:
    """Scenario pipeline: generate → test → evaluate → report."""
    logger.info("Scenario pipeline: fetching scenarios...")
    scenarios = await db.fetch_scenarios(bot_id)
    if not scenarios:
        logger.warning("No scenarios found for bot %s, skipping Scenario pipeline.", bot_id)
        return None

    # Extract tool_config from each scenario for generation
    scenario_configs = []
    for s in scenarios:
        tc = s.get("tool_config")
        if isinstance(tc, dict):
            cfg = {**tc}
        else:
            cfg = {
                "name": s.get("name", ""),
                "description": s.get("description", ""),
                "execution_mode": "data_chaining",
                "parameters": {},
                "response_rules": s.get("response_rules") or [],
            }
        # ensure name
        if "name" not in cfg:
            cfg["name"] = s.get("name", "")
        scenario_configs.append(cfg)

    # Apply scenario_filter from brief (if any) — fuzzy match by keyword
    scenario_filter = (brief or {}).get("scenario_filter")
    if scenario_filter:
        # Extract significant keywords from filter terms (drop common prefixes)
        _skip = {"scenario", "the", "a", "an", "and", "or", "of", "to", "for", "in"}
        filter_keywords: set[str] = set()
        for f in scenario_filter:
            for word in f.lower().replace("_", " ").split():
                if word not in _skip and len(word) > 2:
                    filter_keywords.add(word)

        def _matches(name: str) -> bool:
            name_words = set(name.lower().replace("_", " ").split()) - _skip
            overlap = name_words & filter_keywords
            return len(overlap) >= 1

        scenario_configs = [s for s in scenario_configs if _matches(s.get("name", "") or s.get("description", ""))]
        logger.info("Scenario pipeline: filtered to %d scenarios by test_brief (filter=%s)", len(scenario_configs), scenario_filter)
        if not scenario_configs:
            logger.warning("No scenarios match filter %s, skipping.", scenario_filter)
            return None

    logger.info("Scenario pipeline: %d scenarios, generating test cases...", len(scenario_configs))
    generator = TestCaseGenerator(llm, output_locale=output_locale)
    gen_additions = (brief or {}).get("generator_additions", "")
    cases = await generator.from_scenarios(scenario_configs, extra_instructions=gen_additions)
    logger.info("Scenario pipeline: %d test cases generated, running tests...", len(cases))

    scenarios_map = {s.get("name", ""): s for s in scenario_configs}
    results = await runner.run_batch(cases, bot_id, scenarios=scenarios_map)
    ts = _ts()
    out_dir = RESULTS_DIR / bot_id
    _save_json([msgspec.structs.asdict(r) for r in results], out_dir / f"raw_scenario_{ts}.json")
    logger.info("Scenario pipeline: tests done, evaluating...")

    evaluator = Evaluator(llm, output_locale=output_locale)
    evaluations = await evaluator.evaluate_scenario(results, prompt_context, agent_name, bot_config=bot_config)
    _save_json([msgspec.structs.asdict(e) for e in evaluations], out_dir / f"eval_scenario_{ts}.json")

    report = _build_eval_report(bot_id, agent_name, "scenario", env, results, evaluations)
    report_md = build_scenario_report(report, prompt_context)
    _save_md(report_md, out_dir / f"scenario_report_{ts}.md")
    logger.info("Scenario pipeline: done. Pass rate: %d/%d", report.pass_count, report.total_cases)
    return report


# ── Main entry point ──


async def run_eval(
    env: str,
    agent_id: str,
    test_type: str = "all",
    email: str | list[str] | None = None,
    output_locale: str = "zh-TW",
) -> dict[str, Any]:
    """
    Single entry point for the Agent Quality Testing System.

    Args:
        env: Environment (production / staging / beta)
        agent_id: Bot ID (UUID)
        test_type: "faq" / "scenario" / "all"
        email: Recipient email (optional)
        output_locale: Report language (default zh-TW)

    Returns:
        Summary dict with pass rates and report paths.
    """
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(name)s] %(message)s")

    dsn, api_host = _resolve_env(env)
    ts = _ts()

    # Initialize clients
    db = NeptuneDB(dsn)
    await db.connect()
    llm = LLMClient()
    runner = TestRunner(base_url=api_host, llm=llm, output_locale=output_locale)

    try:
        # Step 0: fetch config + rebuild prompt context
        logger.info("Fetching config for bot %s on %s...", agent_id, env)
        bot_config = await db.fetch_bot_config(agent_id)
        agent_name = bot_config.get("agent_name") or bot_config.get("name") or agent_id

        rebuilder = PromptRebuilder(db)
        prompt_context = await rebuilder.rebuild(agent_id)
        logger.info("Config loaded: agent_name=%s", agent_name)

        # Step 0.5: classify test_brief.txt (if exists)
        brief = await classify_brief(llm)
        if brief.get("classifications"):
            logger.info("Test brief classified: %d directives", len(brief["classifications"]))
            for c in brief["classifications"]:
                logger.info("  [%s → %s] %s", c["category"], c["injection_target"], c["content"][:80])
        else:
            logger.info("No test brief or empty.")

        # Run pipelines based on test_type
        faq_report: EvalReport | None = None
        scenario_report: EvalReport | None = None

        if test_type == "all":
            faq_report, scenario_report = await asyncio.gather(
                _faq_pipeline(db, llm, runner, agent_id, agent_name, env, output_locale, prompt_context, brief, bot_config),
                _scenario_pipeline(db, llm, runner, agent_id, agent_name, env, output_locale, prompt_context, brief, bot_config),
            )
        elif test_type == "faq":
            faq_report = await _faq_pipeline(db, llm, runner, agent_id, agent_name, env, output_locale, prompt_context, brief, bot_config)
        elif test_type == "scenario":
            scenario_report = await _scenario_pipeline(db, llm, runner, agent_id, agent_name, env, output_locale, prompt_context, brief, bot_config)
        else:
            raise ValueError(f"Unknown test_type: {test_type}. Use 'faq', 'scenario', or 'all'.")

        # Build summary
        out_dir = RESULTS_DIR / agent_id
        summary_md = build_summary(agent_name, env, faq_report, scenario_report)
        summary_path = out_dir / f"summary_{ts}.md"
        _save_md(summary_md, summary_path)
        logger.info("Summary saved: %s", summary_path)

        # LLM: generate overall insights from all evaluations
        # LLM: generate insights + actionable recommendations (concurrent)
        llm_insights, llm_recommendations = await asyncio.gather(
            _generate_insights(llm, faq_report, scenario_report, output_locale),
            _generate_recommendations(llm, faq_report, scenario_report, output_locale),
        )

        # Generate unified single-page HTML report
        unified_html = build_unified_report(
            agent_name, env, faq_report, scenario_report,
            prompt_context=prompt_context,
            llm_insights=llm_insights,
            llm_recommendations=llm_recommendations,
        )
        unified_path = out_dir / f"report_{ts}.html"
        _save_md(unified_html, unified_path)
        logger.info("Unified report saved: %s", unified_path)

        # Send email — single HTML attachment
        if email:
            attachments: list[tuple[str, str]] = [(f"report_{agent_id}_{ts}.html", unified_html)]

            subject = f"[Agent Eval] {agent_name} — {env} — {test_type}"
            body_parts = [f"Agent: {agent_name} ({agent_id})", f"Env: {env}", f"Test: {test_type}", ""]
            if faq_report:
                body_parts.append(f"FAQ: {faq_report.pass_count}/{faq_report.total_cases} passed ({_pct(faq_report)})")
            if scenario_report:
                body_parts.append(f"Scenario: {scenario_report.pass_count}/{scenario_report.total_cases} passed ({_pct(scenario_report)})")
            body_parts.append(f"\nReports attached ({len(attachments)} HTML files).")

            to_list = email if isinstance(email, list) else [email]
            ok = await send_report_email(
                to=to_list,
                subject=subject,
                body_text="\n".join(body_parts),
                attachments=attachments,
            )
            if ok:
                logger.info("Email sent to %s", to_list)
            else:
                logger.warning("Email send failed, reports saved locally.")

        # Return summary
        result: dict[str, Any] = {
            "bot_id": agent_id,
            "agent_name": agent_name,
            "env": env,
            "test_type": test_type,
            "output_dir": str(out_dir),
        }
        if faq_report:
            result["faq"] = {
                "total": faq_report.total_cases,
                "pass": faq_report.pass_count,
                "pass_rate": _pct(faq_report),
                "ratings": faq_report.rating_distribution,
            }
        if scenario_report:
            result["scenario"] = {
                "total": scenario_report.total_cases,
                "pass": scenario_report.pass_count,
                "pass_rate": _pct(scenario_report),
                "ratings": scenario_report.rating_distribution,
            }
        return result

    finally:
        await llm.close()
        await db.close()


def _pct(report: EvalReport) -> str:
    if report.total_cases == 0:
        return "0%"
    return f"{report.pass_count / report.total_cases * 100:.0f}%"


# ── CLI wrapper ──

if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Agent Quality Testing System")
    parser.add_argument("env", help="Environment: production / staging / beta")
    parser.add_argument("agent_id", help="Bot ID (UUID)")
    parser.add_argument("--test-type", "-t", default="all", choices=["faq", "scenario", "all"])
    parser.add_argument("--email", "-e", nargs="+", help="Send report to these emails (space-separated)")
    parser.add_argument("--locale", default="zh-TW", help="Output locale (default: zh-TW)")
    args = parser.parse_args()

    result = asyncio.run(
        run_eval(
            env=args.env,
            agent_id=args.agent_id,
            test_type=args.test_type,
            email=args.email,
            output_locale=args.locale,
        )
    )
    print(json_dumps(result, ensure_ascii=False, indent=2))

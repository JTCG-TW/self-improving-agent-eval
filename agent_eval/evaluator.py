"""Evaluator — concurrent per-item LLM evaluation for FAQ and Scenario test results.

Each test result is evaluated independently via a single LLM call.
All evaluations run concurrently with Semaphore(10).
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

import msgspec

from agent_eval.json_utils import dumps as json_dumps
from agent_eval.json_utils import loads as json_loads

from .models import Evaluation, PromptContext, TestResult

if TYPE_CHECKING:
    from .llm_client import LLMClient

logger = logging.getLogger(__name__)

_EVAL_CONCURRENCY = 10

# ── Evaluation output schema (for structured output) ──

_EVAL_RESPONSE_SCHEMA = {
    "name": "evaluation",
    "type": "json_schema",
    "strict": True,
    "schema": {
        "type": "object",
        "properties": {
            "rating": {"type": "string", "enum": ["A", "B", "C", "D"]},
            "match": {"type": "boolean"},
            "error_category": {
                "type": "string",
                "enum": [
                    "scenario_mismatch", "wrong_answer", "incomplete_flow",
                    "tool_failure", "tone_mismatch", "prompt_violation",
                    "prompt_conflict", "none",
                ],
            },
            "comment": {"type": "string"},
            "agent_perspective": {"type": "string", "description": "Required when rating=B, empty otherwise"},
            "suggestion": {"type": "string", "description": "Required when rating=C/D, empty otherwise"},
        },
        "required": ["rating", "match", "error_category", "comment", "agent_perspective", "suggestion"],
        "additionalProperties": False,
    },
}

# ── System Prompts (criteria only, no workflow instructions) ──

_FAQ_CRITERIA = """\
You are a QA engineer evaluating a **single FAQ test result** of AI agent "{agent_name}".
All output text (comment, agent_perspective, suggestion) MUST be written in {output_locale}.
When referring to the AI assistant, always use "AI Agent" — do NOT translate it as "代理" or "代理人".

## Full Prompt Context (what the agent actually sees)
### System Prompt
{rebuilt_system_prompt}

### Scenario Tool Notes
{scenario_tool_notes_json}

## Agent Module Status
{module_status}

## FAQ Evaluation Criteria

Core question: **Does the AI reply cover the key information from the FAQ standard answer?**

1. rating
   - A: Reply fully covers key info in "expect" (FAQ answer), no fabrication
   - B: Covers main info, minor omissions or extras that don't affect correctness
   - C: Misses critical info from "expect", or includes content not in the knowledge base
   - D: Reply completely mismatches "expect", hallucination, or wrong scenario triggered

2. match: Did the agent trigger scenario_search? (FAQ tests expect the search scenario)

3. error_category:
   - wrong_answer / scenario_mismatch / tool_failure / tone_mismatch / none

4. comment: Compare "expect" vs "reply", point out coverage and gaps

5. agent_perspective (REQUIRED when rating=B, empty string otherwise):
   Why didn't it achieve A? System limitation or agent behavior?

6. suggestion (REQUIRED when rating=C/D, empty string otherwise):
   KB gap? response_rules issue? Search miss?\
"""

_SCENARIO_CRITERIA = """\
You are a QA engineer evaluating a **single Scenario test result** of AI agent "{agent_name}".
All output text (comment, agent_perspective, suggestion) MUST be written in {output_locale}.
When referring to the AI assistant, always use "AI Agent" — do NOT translate it as "代理" or "代理人".

## Full Prompt Context (what the agent actually sees)
### System Prompt
{rebuilt_system_prompt}

### Scenario Tool Notes
{scenario_tool_notes_json}

## Agent Module Status
{module_status}

## Scenario Evaluation Criteria

Core: **Did the AI trigger the correct scenario, follow response_rules, comply with agent custom prompt specs, and complete the expected flow?**

### Agent Custom Prompt Compliance
- Check tone vs communication_style
- Check service scope vs description
- Check brand-specific rules vs prompt_elements
- Violation → downgrade (at least B; severe → C/D)

### Single-turn (data_chaining / sop_only)
- A: Correct scenario, follows rules, based on tool results
- B: Correct trigger, minor issues
- C: Violates response_rules or custom specs
- D: Wrong scenario or complete mismatch

### Transfer
- A: is_switch_to_agent=true, transfer message correct
- B: Transfer triggered, minor message issues
- C: Transfer triggered but is_switch_to_agent=false
- D: No transfer triggered

### Multi-turn (collect_and_transfer)
**Evaluate the ENTIRE conversation flow (all turns), not just the last turn.**
- A: Full branch_path completed, correct handling at each stage
- B: Mostly correct, minor issues
- C: Incomplete flow or severe custom spec violation
- D: Completely deviated

Multi-turn checks: partial→patient? refuse→guide? invalid_data→re-prompt? topic_switch→resume? modify→update?

### Common
error_category: scenario_mismatch / wrong_answer / incomplete_flow / tool_failure / tone_mismatch / prompt_violation / prompt_conflict / none

comment: Reference specific rules, describe key turns for multi-turn

agent_perspective (REQUIRED when rating=B, empty otherwise): Why not A? Config vs agent issue?

suggestion (REQUIRED when rating=C/D, empty otherwise): Which prompt part to modify?

## Important
- Transfer: is_switch_to_agent MUST be true to pass
- Carousel showing only product names is normal, do not penalize\
"""

def _build_module_status(bot_config: dict | None) -> str:
    """Extract module on/off status from bot_config for evaluator context."""
    if not bot_config:
        return "Module status unknown (bot_config not provided)"
    modules = bot_config.get("ai_modules", [])
    if not modules:
        return "No module configuration found"
    lines = []
    for m in modules if isinstance(modules, list) else []:
        mtype = m.get("module_type", "")
        enabled = m.get("enabled", False)
        status = "✅ enabled" if enabled else "❌ disabled"
        if mtype == "AIModuleQuickReply":
            lines.append(f"- Quick Reply: {status} — if disabled, empty quick_replies is NORMAL, do NOT penalize")
        elif mtype == "AIModuleTransferHumanAgent":
            lines.append(f"- Transfer to Human: {status}")
        elif mtype == "AIModuleCSAT":
            lines.append(f"- CSAT Survey: {status}")
        else:
            lines.append(f"- {mtype}: {status}")
    return "\n".join(lines) if lines else "No modules configured"


_encoder = msgspec.json.Encoder()


def _serialize_result(result: TestResult) -> str:
    """Serialize TestResult to JSON string for LLM input."""
    d = msgspec.json.decode(_encoder.encode(result), type=dict)
    return json_dumps(d, ensure_ascii=False, indent=2)


class Evaluator:
    """Evaluates test results using concurrent per-item LLM calls."""

    __slots__ = ("_llm", "_output_locale")

    def __init__(self, llm: LLMClient, output_locale: str = "zh-TW") -> None:
        self._llm = llm
        self._output_locale = output_locale

    async def evaluate_faq(
        self,
        results: list[TestResult],
        prompt_context: PromptContext,
        agent_name: str,
        bot_config: dict | None = None,
    ) -> list[Evaluation]:
        if not results:
            return []
        criteria = _FAQ_CRITERIA.format(
            agent_name=agent_name,
            output_locale=self._output_locale,
            rebuilt_system_prompt=prompt_context.system_prompt,
            scenario_tool_notes_json=json_dumps(prompt_context.scenario_tool_notes, ensure_ascii=False, indent=2),
            module_status=_build_module_status(bot_config),
        )
        return await self._evaluate_batch(results, criteria)

    async def evaluate_scenario(
        self,
        results: list[TestResult],
        prompt_context: PromptContext,
        agent_name: str,
        bot_config: dict | None = None,
    ) -> list[Evaluation]:
        if not results:
            return []
        criteria = _SCENARIO_CRITERIA.format(
            agent_name=agent_name,
            output_locale=self._output_locale,
            rebuilt_system_prompt=prompt_context.system_prompt,
            scenario_tool_notes_json=json_dumps(prompt_context.scenario_tool_notes, ensure_ascii=False, indent=2),
            module_status=_build_module_status(bot_config),
        )
        return await self._evaluate_batch(results, criteria)

    async def _evaluate_batch(self, results: list[TestResult], criteria: str) -> list[Evaluation]:
        """Evaluate all results concurrently with Semaphore."""
        sem = asyncio.Semaphore(_EVAL_CONCURRENCY)
        evaluations: list[Evaluation | None] = [None] * len(results)

        async def _eval_one(idx: int) -> None:
            async with sem:
                evaluations[idx] = await self._evaluate_single(idx, results[idx], criteria)

        await asyncio.gather(*[_eval_one(i) for i in range(len(results))])

        # Fill missing evaluations with defaults
        final: list[Evaluation] = []
        for i, ev in enumerate(evaluations):
            if ev is None:
                ev = Evaluation(
                    index=i, match=False, rating="D",
                    comment="Evaluation failed", error_category="none",
                )
            final.append(ev)

        logger.info("Evaluated %d/%d results", sum(1 for e in final if e.comment != "Evaluation failed"), len(results))
        return final

    async def _evaluate_single(self, index: int, result: TestResult, criteria: str) -> Evaluation:
        """Evaluate a single test result via one LLM call."""
        result_json = _serialize_result(result)
        prompt = f"Evaluate this test result (index={index}):\n\n{result_json}"

        try:
            response = await self._llm.response_api(
                input=prompt,
                instructions=criteria,
                response_format=_EVAL_RESPONSE_SCHEMA,
                max_output_tokens=1024,
            )
            text = self._llm.extract_text(response).strip()
            data = json_loads(text)

            return Evaluation(
                index=index,
                rating=data.get("rating", "D"),
                match=data.get("match", False),
                error_category=data.get("error_category", "none"),
                comment=data.get("comment", ""),
                agent_perspective=data.get("agent_perspective", ""),
                suggestion=data.get("suggestion", ""),
            )
        except Exception as exc:
            logger.warning("Evaluation failed for index %d: %s", index, exc)
            return Evaluation(
                index=index, match=False, rating="D",
                comment=f"Evaluation error: {exc}", error_category="none",
            )

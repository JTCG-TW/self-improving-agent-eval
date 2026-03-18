"""LLM-powered test case generation for Agent Quality Testing System."""

from __future__ import annotations

from agent_eval.json_utils import dumps as json_dumps, loads as json_loads
import logging
import re
from typing import Any

import msgspec

from .llm_client import LLMClient
from .models import TestCase

logger = logging.getLogger(__name__)

# ── Prompt Templates (English, from guidebook) ──

_FAQ_PROMPT = """\
You are a QA test engineer. Given the following FAQ list from a knowledge base,
generate {per_answer} natural user questions for each FAQ answer.

Requirements:
1. Diversify question styles: direct, rephrased, edge-case/boundary
2. Simulate real user tone — colloquial, natural language
3. Cover different angles: positive ask, negative ask, conditional ask
4. Generate questions in locale: {output_locale}
5. "expect" = the original FAQ answer verbatim (used as grading baseline)

FAQ list:
{faq_list_json}

Return JSON array:
[{{
  "scenario": "scenario_search",
  "message": "user question in {output_locale}",
  "expect": "original FAQ answer",
  "locale": "{output_locale}",
  "source_faq_id": "faq-xxx"
}}]"""

_SCENARIO_PROMPT = """\
You are a QA test engineer. Given the following AI agent scenario configurations,
generate test cases for each scenario.

Rules:
1. Single-turn scenarios (data_chaining / sop_only / transfer) → 1 test case per scenario
2. Multi-turn scenarios (collect_and_transfer) → expand ALL branch paths, 1 test case per path:
   - Layer 1: Trigger type (explicit request / emotional escalation)
   - Layer 2: Info provision mode (all-at-once / partial per turn / refuse to provide)
   - Layer 3: Anomaly scenarios (invalid data / topic switch mid-flow / modify previously given info)
   - Layer 4: Termination condition (successful transfer / user abandons / timeout)
3. branch_path: describe the test path in {output_locale} so non-technical users can understand it.
   e.g. "明確要求轉接 → 分次提供資料 → 提供無效電話 → 修正後成功轉接"
   Do NOT use English technical terms like "explicit", "partial", "transfer" — use natural language in {output_locale}.
4. expect: describe expected behavior for that path
5. message: only the first trigger message (multi-turn continuation handled by runner)
6. Generate messages in locale: {output_locale}

Scenario configurations:
{scenarios_json}

Return JSON array:
[{{
  "scenario": "scenario_name",
  "message": "first trigger message in {output_locale}",
  "expect": "expected behavior description",
  "locale": "{output_locale}",
  "execution_mode": "data_chaining|collect_and_transfer|transfer|sop_only",
  "branch_path": "explicit → partial → transfer"
}}]"""


def _strip_markdown_fences(text: str) -> str:
    """Remove markdown code fences wrapping JSON."""
    text = text.strip()
    # ```json ... ``` or ``` ... ```
    m = re.search(r"```(?:json)?\s*\n?(.*?)```", text, re.DOTALL)
    if m:
        return m.group(1).strip()
    return text


def _extract_json_array(text: str) -> str:
    """Extract the first JSON array from text, handling markdown fences."""
    text = _strip_markdown_fences(text)
    # Find first [ ... last ]
    start = text.find("[")
    end = text.rfind("]")
    if start != -1 and end != -1 and end > start:
        return text[start : end + 1]
    return text


def _parse_json_array(raw: str) -> list[dict[str, Any]]:
    """Parse LLM output into a list of dicts, with fallback extraction."""
    cleaned = _extract_json_array(raw)
    try:
        result = json_loads(cleaned)
    except (ValueError, TypeError):
        # Try msgspec as fallback
        try:
            result = msgspec.json.decode(cleaned.encode())
        except Exception:
            logger.error("Failed to parse JSON from LLM output: %.200s", cleaned)
            return []
    if not isinstance(result, list):
        return [result] if isinstance(result, dict) else []
    return result


def _dict_to_testcase(d: dict[str, Any], defaults: dict[str, Any] | None = None) -> TestCase:
    """Convert a dict to TestCase, applying defaults for missing fields."""
    defaults = defaults or {}
    merged = {**defaults, **{k: v for k, v in d.items() if v is not None}}

    return TestCase(
        scenario=merged.get("scenario", ""),
        message=merged.get("message", ""),
        locale=merged.get("locale", "zh-TW"),
        expect=merged.get("expect", ""),
        image_urls=merged.get("image_urls", []),
        execution_mode=merged.get("execution_mode", "data_chaining"),
        source=merged.get("source", "auto"),
        source_faq_id=merged.get("source_faq_id", ""),
        branch_path=merged.get("branch_path", ""),
    )


class TestCaseGenerator:
    """LLM-powered test case generator."""

    __slots__ = ("_llm", "_locale")

    def __init__(self, llm: LLMClient, output_locale: str = "zh-TW") -> None:
        self._llm = llm
        self._locale = output_locale

    async def _call_llm(self, prompt: str) -> str:
        """Call LLM and extract text response."""
        resp = await self._llm.response_api(prompt, temperature=0.7, top_p=None)
        return LLMClient.extract_text(resp)

    async def from_faq(
        self,
        faq_list: list[dict],
        per_answer: int = 3,
        extra_instructions: str = "",
    ) -> list[TestCase]:
        """From FAQ answers, reverse-engineer natural user questions.

        Each FAQ answer produces ``per_answer`` diverse user questions.
        Uses the English prompt template from guidebook Task 1.
        """
        if not faq_list:
            return []

        prompt = _FAQ_PROMPT.format(
            per_answer=per_answer,
            output_locale=self._locale,
            faq_list_json=json_dumps(faq_list, ensure_ascii=False, indent=2),
        )
        if extra_instructions:
            prompt += f"\n\n## Additional Instructions from Test Brief\n{extra_instructions}"

        raw = await self._call_llm(prompt)
        items = _parse_json_array(raw)

        if not items:
            logger.warning("FAQ generation returned no items, raw=%.300s", raw)
            return []

        defaults = {"execution_mode": "data_chaining", "source": "auto"}
        cases: list[TestCase] = []
        for item in items:
            # Ensure scenario is scenario_search for FAQ cases
            item.setdefault("scenario", "scenario_search")
            item["locale"] = item.get("locale", self._locale)
            cases.append(_dict_to_testcase(item, defaults))

        logger.info("Generated %d FAQ test cases from %d FAQs", len(cases), len(faq_list))
        return cases

    async def from_scenarios(
        self,
        scenarios: list[dict],
        extra_instructions: str = "",
    ) -> list[TestCase]:
        """From scenario configs, generate test cases.

        Single-turn scenarios produce 1 case each.
        Multi-turn (collect_and_transfer) scenarios are expanded into all
        branch paths by the LLM.
        """
        if not scenarios:
            return []

        prompt = _SCENARIO_PROMPT.format(
            output_locale=self._locale,
            scenarios_json=json_dumps(scenarios, ensure_ascii=False, indent=2),
        )
        if extra_instructions:
            prompt += f"\n\n## Additional Instructions from Test Brief\n{extra_instructions}"

        raw = await self._call_llm(prompt)
        items = _parse_json_array(raw)

        if not items:
            logger.warning("Scenario generation returned no items, raw=%.300s", raw)
            return []

        cases: list[TestCase] = []
        for item in items:
            item["locale"] = item.get("locale", self._locale)
            item.setdefault("source", "auto")
            cases.append(_dict_to_testcase(item))

        logger.info(
            "Generated %d scenario test cases from %d scenarios",
            len(cases),
            len(scenarios),
        )
        return cases

    async def from_scenario_single(
        self,
        scenarios: list[dict],
        scenario_name: str,
    ) -> TestCase:
        """Generate a single test case for a specific scenario.

        Filters scenarios to the matching name, then generates one case.
        """
        matched = [s for s in scenarios if s.get("name") == scenario_name]
        if not matched:
            raise ValueError(f"Scenario not found: {scenario_name}")

        # Use the same prompt but with a single scenario
        prompt = _SCENARIO_PROMPT.format(
            output_locale=self._locale,
            scenarios_json=json_dumps(matched, ensure_ascii=False, indent=2),
        )

        raw = await self._call_llm(prompt)
        items = _parse_json_array(raw)

        if not items:
            raise ValueError(f"LLM returned no test case for scenario: {scenario_name}")

        # Take the first generated case
        item = items[0]
        item["locale"] = item.get("locale", self._locale)
        item.setdefault("source", "auto")
        return _dict_to_testcase(item)

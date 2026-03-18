"""Test Brief Classifier — LLM auto-classifies user-provided text into prompt injection points."""

from __future__ import annotations

from agent_eval.json_utils import loads as json_loads
from pathlib import Path
from typing import Any

from agent_eval.llm_client import LLMClient

BRIEF_PATH = Path(__file__).parent / "test_brief.txt"

_CLASSIFY_PROMPT = """\
You are a QA test configuration assistant. The user has provided a free-form text brief \
for testing an AI customer service agent. Analyze the content and classify it into one or \
more categories, then extract actionable directives for each.

Categories:
1. "test_scope" — Limits WHAT to test (e.g. "only test order queries", "skip transfer scenarios")
   → Affects: which scenarios/FAQs to include, test case generation
2. "test_data" — Provides specific data for testing (e.g. order numbers, user IDs, product names)
   → Affects: test case message content, multi-turn fake data
3. "eval_criteria" — Adds evaluation rules (e.g. "must mention return policy", "tone should be formal")
   → Affects: evaluation prompt, grading criteria
4. "context" — Background info that helps understand the brand/situation (e.g. "ongoing promotion", "known bug")
   → Affects: both generation and evaluation as additional context

Return JSON:
{
  "classifications": [
    {
      "category": "test_scope|test_data|eval_criteria|context",
      "content": "extracted directive in original language",
      "injection_target": "generator|evaluator|both|runner"
    }
  ],
  "generator_additions": "text to append to generator prompts (or empty string)",
  "evaluator_additions": "text to append to evaluator prompts (or empty string)",
  "runner_additions": "text to append to runner config (or empty string)",
  "scenario_filter": ["scenario_name_1"] or null if no filter,
  "test_data_overrides": {"key": "value"} or null
}

Only return JSON, no other text.

User brief:
{brief_text}
"""


async def classify_brief(llm: LLMClient, brief_text: str | None = None) -> dict[str, Any]:
    """Classify test brief text and return injection directives.

    If brief_text is None, reads from test_brief.txt. If file is empty/missing, returns empty config.
    """
    if brief_text is None:
        if not BRIEF_PATH.exists():
            return _empty()
        brief_text = BRIEF_PATH.read_text(encoding="utf-8").strip()

    if not brief_text:
        return _empty()

    prompt = _CLASSIFY_PROMPT.replace("{brief_text}", brief_text)
    response = await llm.response_api(prompt, max_output_tokens=2048)
    text = LLMClient.extract_text(response).strip()

    # strip markdown fences
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else text[3:]
    if text.endswith("```"):
        text = text.rsplit("```", 1)[0]
    text = text.strip()

    try:
        return json_loads(text)
    except (ValueError, TypeError):
        # try to find JSON object
        start = text.find("{")
        end = text.rfind("}") + 1
        if start >= 0 and end > start:
            return json_loads(text[start:end])
        return _empty()


def _empty() -> dict[str, Any]:
    return {
        "classifications": [],
        "generator_additions": "",
        "evaluator_additions": "",
        "runner_additions": "",
        "scenario_filter": None,
        "test_data_overrides": None,
    }

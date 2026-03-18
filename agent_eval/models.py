"""Data models for Agent Quality Testing System."""

from __future__ import annotations

from typing import Any

from msgspec import Struct, field


class TestCase(Struct, frozen=True):
    """A single test case to execute."""

    scenario: str
    message: str
    locale: str = "zh-TW"
    expect: str = ""
    image_urls: list[str] = field(default_factory=list)
    execution_mode: str = "data_chaining"
    source: str = "auto"  # auto / manual / replay
    source_faq_id: str = ""
    branch_path: str = ""  # multi-turn branch path


class TestResult(Struct, frozen=False):
    """Result of a single test execution."""

    scenario: str
    message: str
    expect: str
    locale: str
    status_code: int
    elapsed_sec: float
    reply: str = ""
    quick_replies: list[Any] = field(default_factory=list)
    is_switch_to_agent: bool = False
    usage: dict[str, Any] = field(default_factory=dict)
    iter_usages: list[dict[str, Any]] = field(default_factory=list)
    turns: list[dict[str, Any]] = field(default_factory=list)
    triggered_scenario: str = ""
    tool_path: list[str] = field(default_factory=list)
    resources: list[dict[str, Any]] = field(default_factory=list)
    execution_mode: str = "data_chaining"
    branch_path: str = ""


class Evaluation(Struct, frozen=False):
    """LLM evaluation of a single test result."""

    index: int
    match: bool
    rating: str  # A/B/C/D
    comment: str
    error_category: str = ""
    agent_perspective: str = ""  # required when rating=B
    suggestion: str = ""  # required when rating=C/D


class PromptContext(Struct, frozen=True):
    """Rebuilt prompt context from DB data."""

    system_prompt: str
    scenario_tool_notes: dict[str, str] = field(default_factory=dict)
    prompt_elements: dict[str, Any] = field(default_factory=dict)


class EvalReport(Struct, frozen=False):
    """Aggregated report for one test type."""

    bot_id: str
    agent_name: str
    test_type: str  # faq / scenario
    env: str
    total_cases: int = 0
    pass_count: int = 0
    rating_distribution: dict[str, int] = field(default_factory=dict)
    total_elapsed_sec: float = 0.0
    total_tokens: int = 0
    total_cost: float = 0.0
    results: list[TestResult] = field(default_factory=list)
    evaluations: list[Evaluation] = field(default_factory=list)

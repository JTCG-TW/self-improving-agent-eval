"""Test runner — executes test cases via Neptune HTTP API (iALB).

Supports single-turn, multi-turn (LLM sub-agent), and batch execution.
Uses aiohttp for all HTTP calls.
"""

from __future__ import annotations

import asyncio
import logging
import os
import uuid
from time import perf_counter
from typing import Any, cast

import aiohttp

from agent_eval.json_utils import dumps as json_dumps, loads as json_loads
from agent_eval.llm_client import LLMClient
from agent_eval.models import TestCase, TestResult

logger = logging.getLogger(__name__)

_API_SUFFIX = "/api/v3/raccoon_ai/saas/chat"
_MAX_TURNS = 6
_MULTI_TURN_MODES = frozenset({"collect_and_transfer"})

# ── Sub-Agent prompt for multi-turn conversations ──

_SUB_AGENT_SYSTEM_PROMPT = """\
You are simulating a real customer in a multi-turn conversation with AI agent "{agent_name}".
Your goal is to follow the branch path: {branch_path}

Scenario: {scenario_name}
Parameters the AI needs to collect: {parameters_json}

## Branch Path Behavior Rules
- "all_at_once": provide all required info in a single message
- "partial": provide info one piece at a time, do not volunteer extra
- "refuse": refuse to provide some field, express reluctance or concern
- "invalid_data": provide incorrectly formatted data (e.g. wrong phone format)
- "topic_switch": mid-conversation, ask an unrelated question, then return to the flow
- "modify": after providing a field, change it in a later turn ("sorry, I gave the wrong number")
- "abandon": after a few turns, say you changed your mind and don't need the transfer anymore
- "emotional": start with frustration/anger, e.g. "你根本沒在幫我！我要找真人！"

## Fake Data
- Name: 王小明 / Wang Xiao-Ming
- Phone: 0912345678
- Email: test@example.com
- UID: TEST12345
- Order ID: ORD-20260318-001

## Rules
1. Stay in character as a real customer throughout
2. Generate messages in {output_locale}
3. After each AI reply, decide your next message based on the current stage in branch_path
4. If AI triggers transfer (switch_to_agent=true) or conversation naturally ends, respond with exactly: null
5. Maximum {max_turns} turns
6. Do NOT be overly cooperative — follow the branch_path behavior strictly
"""

_NEXT_MSG_PROMPT = """\
You are a test customer following branch path: {branch_path}

Conversation so far:
{history}

AI's latest reply:
{ai_reply}

Current turn: {turn_number}
Parameters AI needs: {param_names}
Parameter definitions: {parameters_json}

Based on the AI reply and your branch path behavior, generate your next message.
- Use fake data: 王小明, 0912345678, test@example.com, TEST12345
- If AI already indicated transfer or conversation is complete, return null.

Return JSON only: {{"message": "your reply"}} or {{"message": null}}
"""


def _build_payload(
    message: str,
    *,
    locale: str,
    bot_id: str,
    conv_id: str | None = None,
    image_urls: list[str] | None = None,
) -> dict[str, Any]:
    """Build Neptune chat API payload."""
    content: list[dict[str, Any]] = [{"type": "text", "text": message}]
    if image_urls:
        content.extend({"type": "image_url", "image_url": {"url": url}} for url in image_urls)
    return {
        "conversation_id": conv_id or uuid.uuid4().hex,
        "ticket_id": uuid.uuid4().hex,
        "message_id": uuid.uuid4().hex,
        "locale": locale,
        "bot_id": bot_id,
        "mode": "response",
        "chat_history": [{"role": "user", "content": content}],
        "enable_summary": False,
        "enable_multi_sub_agents": False,
    }


def _extract_tool_path(response: dict[str, Any]) -> tuple[list[str], str]:
    """Extract tool_path and triggered_scenario from iter_usages."""
    iter_usages = response.get("metadata", {}).get("iter_usages", [])
    tool_path: list[str] = []
    triggered_scenario = ""
    for iu in iter_usages:
        for tn in iu.get("tool_names", []):
            tool_path.append(tn)
            if tn.startswith("scenario_"):
                triggered_scenario = tn
    return tool_path, triggered_scenario


def _extract_resources(response: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract knowledge/product/link resources from response.

    Parses both top-level sources and agent_references content (which contains
    the actual search results with know_*/prod_* IDs).
    """
    resources: list[dict[str, Any]] = []

    # Top-level sources (knowledges_source, products_source, links_source)
    for key in ("knowledges_source", "products_source", "links_source"):
        for item in response.get(key, []) or []:
            if isinstance(item, dict) and item:
                resources.append({"type": key, **item})

    # Deep parse agent_references → content → knowledge/product
    for ref in response.get("agent_references", []) or []:
        if not isinstance(ref, dict):
            continue
        content = ref.get("content")
        if not isinstance(content, dict):
            continue
        for k in content.get("knowledge", []) or []:
            if isinstance(k, dict):
                resources.append({
                    "type": "knowledge",
                    "id": k.get("id", ""),
                    "question": k.get("question", ""),
                    "answer": k.get("answer", ""),
                    "score": k.get("score", 0),
                })
        for p in content.get("product", []) or []:
            if isinstance(p, dict):
                resources.append({
                    "type": "product",
                    "id": p.get("id", ""),
                    "title": p.get("title", ""),
                    "uri": p.get("uri", ""),
                    "score": p.get("score", 0),
                })

    return resources


class TestRunner:
    """HTTP-based test runner for Neptune API."""

    __slots__ = ("api_path", "base_url", "headers", "llm", "output_locale", "timeout")

    def __init__(
        self,
        base_url: str,
        llm: LLMClient,
        output_locale: str = "zh-TW",
        timeout: int = 120,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.llm = llm
        self.output_locale = output_locale
        self.timeout = timeout

        # Remote host detection: prepend /chat for non-local
        is_local = "127.0.0.1" in self.base_url or "localhost" in self.base_url
        root_prefix = "" if is_local else "/chat"
        self.api_path = f"{root_prefix}{_API_SUFFIX}"

        # Headers: skip JTCG + canary routing (from env)
        self.headers: dict[str, str] = {
            "X-Skip-JTCG": "true",
            "Content-Type": "application/json",
        }
        if os.environ.get("USE_CANARY", "").lower() in ("true", "1", "yes"):
            self.headers["X-JTCG-CANARY"] = "true"
            logger.info("Canary routing enabled (X-JTCG-CANARY: true)")

    def _full_url(self) -> str:
        return f"{self.base_url}{self.api_path}"

    async def run_single(self, case: TestCase, bot_id: str) -> TestResult:
        """Execute a single API call test and return TestResult."""
        payload = _build_payload(
            case.message,
            locale=case.locale,
            bot_id=bot_id,
            image_urls=case.image_urls or None,
        )

        timeout = aiohttp.ClientTimeout(total=self.timeout)
        t0 = perf_counter()
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(self._full_url(), json=payload, headers=self.headers) as resp:
                    status_code = resp.status
                    body = await resp.read()
                    elapsed = perf_counter() - t0
        except (aiohttp.ClientError, OSError) as exc:
            elapsed = perf_counter() - t0
            logger.error("API request failed: %s", exc)
            return TestResult(
                scenario=case.scenario,
                message=case.message,
                expect=case.expect,
                locale=case.locale,
                status_code=0,
                elapsed_sec=round(elapsed, 2),
                reply=f"HTTP Error: {exc}",
                execution_mode=case.execution_mode,
                branch_path=case.branch_path,
            )

        result = TestResult(
            scenario=case.scenario,
            message=case.message,
            expect=case.expect,
            locale=case.locale,
            status_code=status_code,
            elapsed_sec=round(elapsed, 2),
            execution_mode=case.execution_mode,
            branch_path=case.branch_path,
        )

        if status_code == 200:
            data = cast(dict[str, Any], json_loads(body))
            result.reply = data.get("reply", "")
            result.quick_replies = data.get("quick_replies", [])
            result.is_switch_to_agent = data.get("switch_to_agent", False)

            metadata = data.get("metadata", {})
            result.usage = metadata.get("usage", {})
            result.iter_usages = metadata.get("iter_usages", [])

            tool_path, triggered_scenario = _extract_tool_path(data)
            result.tool_path = tool_path
            result.triggered_scenario = triggered_scenario
            result.resources = _extract_resources(data)
        else:
            result.reply = body.decode("utf-8", errors="replace")[:500]

        return result

    async def run_multi_turn(
        self,
        case: TestCase,
        bot_id: str,
        scenario: dict[str, Any],
    ) -> TestResult:
        """Execute a multi-turn conversation test using LLM sub-agent."""
        conv_id = uuid.uuid4().hex
        turns: list[dict[str, Any]] = []
        msg = case.message
        total_elapsed = 0.0
        all_iter_usages: list[dict[str, Any]] = []
        last_data: dict[str, Any] = {}

        params = scenario.get("parameters", {})
        param_names = ", ".join(params.keys()) if params else "unknown"

        timeout = aiohttp.ClientTimeout(total=self.timeout)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            for turn_num in range(1, _MAX_TURNS + 1):
                payload = _build_payload(msg, locale=case.locale, bot_id=bot_id, conv_id=conv_id)
                t0 = perf_counter()
                try:
                    async with session.post(self._full_url(), json=payload, headers=self.headers) as resp:
                        status_code = resp.status
                        body = await resp.read()
                except (aiohttp.ClientError, OSError) as exc:
                    turns.append({"turn": turn_num, "user": msg, "reply": f"HTTP Error: {exc}", "is_transfer": False})
                    break
                turn_elapsed = perf_counter() - t0
                total_elapsed += turn_elapsed

                if status_code != 200:
                    turns.append({
                        "turn": turn_num,
                        "user": msg,
                        "reply": f"HTTP {status_code}: {body.decode('utf-8', errors='replace')[:200]}",
                        "is_transfer": False,
                    })
                    break

                data = json_loads(body)
                last_data = data
                reply = data.get("reply", "")
                is_transfer = data.get("switch_to_agent", False)
                metadata = data.get("metadata", {})
                all_iter_usages.extend(metadata.get("iter_usages", []))

                turns.append({
                    "turn": turn_num,
                    "user": msg,
                    "reply": reply,
                    "is_transfer": is_transfer,
                    "elapsed": round(turn_elapsed, 2),
                })
                logger.info(
                    "Turn %d: %s... -> %s (%0.1fs)",
                    turn_num,
                    msg[:30],
                    "TRANSFER" if is_transfer else reply[:40],
                    turn_elapsed,
                )

                if is_transfer:
                    break

                # Generate next user message via LLM sub-agent
                next_msg = await self._generate_next_message(
                    case=case,
                    scenario=scenario,
                    ai_reply=reply,
                    turns=turns,
                    param_names=param_names,
                    parameters_json=json_dumps(params, ensure_ascii=False),
                )
                if not next_msg:
                    break
                msg = next_msg

        # Build result
        last_reply = turns[-1]["reply"] if turns else ""
        tool_path, triggered_scenario = _extract_tool_path(last_data) if last_data else ([], "")
        resources = _extract_resources(last_data) if last_data else []

        return TestResult(
            scenario=case.scenario,
            message=case.message,
            expect=case.expect,
            locale=case.locale,
            status_code=200 if last_data else 0,
            elapsed_sec=round(total_elapsed, 2),
            reply=last_reply,
            quick_replies=last_data.get("quick_replies", []),
            is_switch_to_agent=any(t.get("is_transfer") for t in turns),
            usage=last_data.get("metadata", {}).get("usage", {}),
            iter_usages=all_iter_usages,
            turns=turns,
            triggered_scenario=triggered_scenario,
            tool_path=tool_path,
            resources=resources,
            execution_mode=case.execution_mode,
            branch_path=case.branch_path,
        )

    async def _generate_next_message(
        self,
        *,
        case: TestCase,
        scenario: dict[str, Any],
        ai_reply: str,
        turns: list[dict[str, Any]],
        param_names: str,
        parameters_json: str,
    ) -> str | None:
        """Use LLM to generate the next user message for multi-turn tests."""
        history = "\n".join(
            f"Turn {t['turn']}:\n  User: {t['user']}\n  AI: {t['reply'][:300]}"
            for t in turns
        )
        prompt = _NEXT_MSG_PROMPT.format(
            branch_path=case.branch_path,
            history=history,
            ai_reply=ai_reply[:500],
            turn_number=len(turns) + 1,
            param_names=param_names,
            parameters_json=parameters_json,
        )

        system = _SUB_AGENT_SYSTEM_PROMPT.format(
            agent_name=scenario.get("name", "AI Agent"),
            branch_path=case.branch_path,
            scenario_name=case.scenario,
            parameters_json=parameters_json,
            output_locale=self.output_locale,
            max_turns=_MAX_TURNS,
        )

        try:
            resp = await self.llm.response_api(
                input=prompt,
                instructions=system,
                temperature=0.7,
                top_p=None,
                max_output_tokens=256,
            )
            text = self.llm.extract_text(resp)
            parsed = cast(dict[str, Any], json_loads(text))
            return parsed.get("message")
        except (ValueError, KeyError, TypeError) as exc:
            logger.warning("Failed to parse LLM next-message response: %s", exc)
            return None
        except Exception as exc:
            logger.error("LLM sub-agent error: %s", exc)
            return None

    async def run_batch(
        self,
        cases: list[TestCase],
        bot_id: str,
        concurrency: int = 10,
        scenarios: dict[str, dict[str, Any]] | None = None,
    ) -> list[TestResult]:
        """Batch execution with automatic routing.

        Args:
            cases: Test cases to execute.
            bot_id: Target bot ID.
            concurrency: Max concurrent single-turn requests.
            scenarios: Mapping of scenario_name -> scenario config (for multi-turn).

        Returns:
            Results in the same order as input cases.
        """
        scenarios = scenarios or {}

        # Split into single-turn and multi-turn
        single_indices: list[int] = []
        multi_indices: list[int] = []
        for i, case in enumerate(cases):
            if case.execution_mode in _MULTI_TURN_MODES and case.branch_path:
                multi_indices.append(i)
            else:
                single_indices.append(i)

        results: list[TestResult | None] = [None] * len(cases)

        # Single-turn: Semaphore(concurrency)
        single_sem = asyncio.Semaphore(concurrency)

        async def _run_single_with_sem(idx: int) -> None:
            async with single_sem:
                results[idx] = await self.run_single(cases[idx], bot_id)

        # Multi-turn: Semaphore(5)
        multi_sem = asyncio.Semaphore(5)

        async def _run_multi_with_sem(idx: int) -> None:
            case = cases[idx]
            scenario = scenarios.get(case.scenario, {})
            async with multi_sem:
                results[idx] = await self.run_multi_turn(case, bot_id, scenario)

        # Execute all concurrently
        tasks: list[asyncio.Task[None]] = []
        for idx in single_indices:
            tasks.append(asyncio.create_task(_run_single_with_sem(idx)))
        for idx in multi_indices:
            tasks.append(asyncio.create_task(_run_multi_with_sem(idx)))

        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

        # Replace any None entries (from exceptions) with error results
        final: list[TestResult] = []
        for i, r in enumerate(results):
            if r is None:
                case = cases[i]
                r = TestResult(
                    scenario=case.scenario,
                    message=case.message,
                    expect=case.expect,
                    locale=case.locale,
                    status_code=0,
                    elapsed_sec=0.0,
                    reply="Task failed with exception",
                    execution_mode=case.execution_mode,
                    branch_path=case.branch_path,
                )
            final.append(r)

        return final

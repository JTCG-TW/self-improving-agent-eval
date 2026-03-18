"""DB read-only access layer for Neptune PostgreSQL.

Uses psqlpy (same as Neptune core). All queries are SELECT-only.
"""

from __future__ import annotations

import logging
from typing import Any

from psqlpy import ConnectionPool

from agent_eval.json_utils import loads as json_loads

logger = logging.getLogger(__name__)

# ── SQL ──

_FETCH_BOT_CONFIG_SQL = """
SELECT
    b.app_agent_id AS bot_id,
    bc.name, bc.description,
    COALESCE(bc.welcome_message, '') AS welcome_message,
    bc.response_language_mode,
    bc.default_response_language,
    bc.chinese_preference,
    COALESCE(bc.communication_style, '') AS communication_style,

    -- agent
    a.id AS agent_id,
    a.name AS agent_name,
    COALESCE(a.metadata, '{}'::json)::text AS agent_metadata,

    -- llm
    json_build_object(
        'provider', l.provider,
        'model_name', l.model_name,
        'temperature', l.temperature,
        'max_tokens', l.max_tokens
    )::text AS llm_config,

    -- prompt (merge default + custom elements)
    json_build_object(
        'template_string', pt.prompt_template,
        'default_elements', COALESCE(pt.default_prompt_elements, '{}'::json),
        'elements', COALESCE(p.prompt_elements, '{}'::json)
    )::text AS prompt_config,

    -- modules
    COALESCE(
        (
            SELECT jsonb_agg(
                jsonb_build_object(
                    'module_type', am.ai_moduleable_type,
                    'enabled', am.enabled,
                    'config', am.config,
                    'details', CASE
                        WHEN am.ai_moduleable_type = 'AIModuleTransferHumanAgent'
                            THEN (SELECT to_jsonb(d) FROM ai_module_transfer_human_agents d WHERE d.id = am.ai_moduleable_id)
                        WHEN am.ai_moduleable_type = 'AIModuleQuickReply'
                            THEN (SELECT to_jsonb(d) FROM ai_module_quick_replies d WHERE d.id = am.ai_moduleable_id)
                        WHEN am.ai_moduleable_type = 'AIModuleCSAT'
                            THEN (SELECT to_jsonb(d) FROM ai_module_csats d WHERE d.id = am.ai_moduleable_id)
                        ELSE 'null'::jsonb
                    END
                )
            )
            FROM ai_modules am
            WHERE am.bot_id = b.app_agent_id
        ), '[]'::jsonb
    )::text AS ai_modules

FROM bots b
INNER JOIN bot_configs bc ON b.app_agent_id = bc.bot_id
LEFT JOIN ai_agents a ON a.bot_id = b.app_agent_id
LEFT JOIN ai_llms l ON l.agent_id = a.id
LEFT JOIN ai_prompts p ON p.agent_id = a.id
LEFT JOIN ai_prompt_templates pt ON p.prompt_template_id = pt.id
WHERE b.app_agent_id = $1
"""

_FETCH_SCENARIOS_SQL = """
SELECT s.id, s.name, s.tool_config, s.description,
       s.response_rules, s.triggers, s.priority
FROM ai_troubleshoot_scenarios s
JOIN ai_troubleshoot_templates t ON s.template_id = t.id
JOIN ai_agents a ON t.agent_id = a.id
WHERE a.bot_id = $1 AND s.is_active = true
ORDER BY s.priority, s.id
"""

_FETCH_FAQ_SQL = """
SELECT kt.id, kt.question, kt.answer, kt.locale,
       k.topic, k.sub_topic
FROM knowledge_translations kt
JOIN knowledges k ON kt.knowledge_id = k.id
WHERE kt.bot_id = $1 AND k.status = 1
"""

_FETCH_ALL_BOT_IDS_SQL = """
SELECT DISTINCT a.bot_id,
       bc.name AS bot_name
FROM ai_agents a
JOIN ai_troubleshoot_templates t ON t.agent_id = a.id
JOIN ai_troubleshoot_scenarios s ON s.template_id = t.id
JOIN bot_configs bc ON bc.bot_id = a.bot_id
WHERE s.is_active = true
ORDER BY bc.name
"""


def _parse_json_field(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json_loads(value)
        except Exception:
            return value
    return value


class NeptuneDB:
    """Read-only access to Neptune PostgreSQL via psqlpy."""

    __slots__ = ("_dsn", "_pool")

    def __init__(self, dsn: str) -> None:
        self._dsn = dsn
        self._pool: ConnectionPool | None = None

    async def connect(self) -> None:
        self._pool = ConnectionPool(
            dsn=self._dsn,
            max_db_pool_size=5,
            application_name="agent_eval",
        )
        logger.info("DB pool initialized")

    async def close(self) -> None:
        if self._pool is not None:
            self._pool.close()
            self._pool = None

    async def __aenter__(self) -> NeptuneDB:
        await self.connect()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    # ── Internal helpers ──

    async def _fetch_all(self, query: str, params: list | None = None) -> list[dict[str, Any]]:
        assert self._pool is not None, "call connect() first"
        conn = await self._pool.connection()
        result = await conn.fetch(query, params or [])
        return result.result() or []

    async def _fetch_one(self, query: str, params: list | None = None) -> dict[str, Any] | None:
        rows = await self._fetch_all(query, params)
        return rows[0] if rows else None

    # ── Public queries ──

    async def fetch_bot_config(self, bot_id: str) -> dict[str, Any]:
        row = await self._fetch_one(_FETCH_BOT_CONFIG_SQL, [bot_id])
        if row is None:
            raise ValueError(f"bot_id={bot_id!r} not found")
        for key in ("agent_metadata", "llm_config", "prompt_config", "ai_modules"):
            row[key] = _parse_json_field(row.get(key))
        return row

    async def fetch_scenarios(self, bot_id: str) -> list[dict[str, Any]]:
        rows = await self._fetch_all(_FETCH_SCENARIOS_SQL, [bot_id])
        for d in rows:
            for key in ("tool_config", "response_rules", "triggers"):
                d[key] = _parse_json_field(d.get(key))
        return rows

    async def fetch_faq(self, bot_id: str) -> list[dict[str, Any]]:
        return await self._fetch_all(_FETCH_FAQ_SQL, [bot_id])

    async def fetch_all_bot_ids(self) -> list[dict[str, Any]]:
        return await self._fetch_all(_FETCH_ALL_BOT_IDS_SQL)

# Agent Quality Testing System — 設計規劃文件

> 日期：2026-03-18
> 定位：**完全獨立於 Neptune core 的外部測試系統**
> 與 Neptune 的交互方式：HTTP API（iALB）+ DB 直連
> Demo 觸發：人工操作 | LLM：OpenAI

---

## 0. Demo Must-Have 規格

### 出題方式

| # | 來源 | 題數 | 多輪 | 說明 |
|---|------|------|------|------|
| 1 | FAQ A → Q | 每 A 產 3Q | 否 | 從 DB 撈 FAQ 答案，LLM 反推用戶可能提問 |
| 3 | Scenario | 1:1 + 分支覆蓋 | **是** | 每個場景至少 1 題；多輪場景按分支路徑各 1 題 |
| 4 | Scenario | 1 | 視場景 | 快速驗證單一場景 |
| 5 | 用戶上傳 Q | 自訂 | — | **先不做** |

### 每題必要產出

| 欄位 | 來源 |
|------|------|
| Q（問題） | 自動生成或用戶提供 |
| A（回答） | API response `reply` |
| Scenario | `iter_usages[0].tool_names` 中的 `scenario_*` |
| Tool Name | `iter_usages[*].tool_names` 全部展開 |
| 參考 Resource | API response `knowledges_source` / `products_source` / `agent_references` |

### 報告寄送

- 格式：JSON + Markdown
- 寄送：Email（測試完成後自動寄出）
- LLM：OpenAI API

---

## 1. 背景與目標

Neptune 是一套 AI 客服 Agent 系統，使用 ReAct executor 搭配 scenario 配置驅動 agent 行為。每個品牌的場景配置存在 DB `ai_troubleshoot_scenarios.tool_config` JSONB 欄位。

### 目標

建構一套**完全獨立的黑盒測試系統**：
- 透過 **API call iALB** 執行測試（不依賴 Neptune 本地程式碼）
- 透過 **DB 直連（只讀）** 撈取 FAQ、場景配置、bot 設定
- 讓評估 LLM 看到完整 prompt 上下文進行評分與診斷
- 報告自動寄送 Email

### 與 Neptune 的交互邊界

| 交互方式 | 用途 | 方向 |
|----------|------|------|
| HTTP API (iALB) | 執行測試（送訊息、收回覆） | 只讀 |
| DB 讀取 | 撈 FAQ、bot_config、scenario tool_config、prompt_elements | **只讀** |
| OpenAI API | 出題、評分 | 外部 |

**不接觸的部分：** Neptune 原始碼、本地 JSON 檔案、DB 寫入、部署流程。

### 核心流程

```
          ┌───────────────────────────────────────┐
          │            出題來源                     │
          │  FAQ A→3Q / Scenario(1:1+多輪分支全覆蓋) │
          └──────────────────┬────────────────────┘
                             ▼
                    ┌─────────────┐
                    │  TestRunner  │──── API call iALB ────▶ Neptune Server
                    │  (黑盒測試)  │◀── response + metadata ─┘
                    └──────┬──────┘
                           ▼
              ┌────────────────────────┐
              │  結果提取               │
              │  Q / A / Scenario      │
              │  Tool / Resource       │
              └────────────┬───────────┘
                           ▼
              ┌────────────────────────┐
              │  Evaluator             │
              │  LLM 評分 + 錯誤分類   │
              │  (看得到完整 prompt)    │
              └────────────┬───────────┘
                           ▼
              ┌────────────────────────┐
              │  報告 → Email 寄送     │
              └────────────────────────┘
```

---

## 2. 架構設計

### 目錄結構（獨立專案）

```
agent-eval/
├── __init__.py
├── models.py              # 資料模型
├── db.py                  # DB 連線 + 只讀查詢（直連 Neptune DB）
├── generator.py           # LLM Task 1+2：測試案例生成
├── runner.py              # HTTP API 測試執行器（含多輪）
├── prompt_rebuilder.py    # 從 DB 重建完整 prompt context
├── evaluator.py           # LLM Task 3A+3B：逐筆評鑑（含 read/save 工具）
├── report.py              # 3 份 Markdown 報告生成
├── email.py               # Email 寄送
├── main.py                # run_eval() 入口 + 4 階段編排
└── results/               # 測試結果
    └── {bot_id}/
        ├── raw_faq_{timestamp}.json
        ├── raw_scenario_{timestamp}.json
        ├── eval_faq_{timestamp}.json
        ├── eval_scenario_{timestamp}.json
        ├── summary_{timestamp}.md
        ├── faq_report_{timestamp}.md
        └── scenario_report_{timestamp}.md
```

### 資料模型 (`models.py`)

```python
from msgspec import Struct, field

class TestCase(Struct):
    scenario: str                    # 預期觸發的 scenario
    message: str                     # 使用者訊息
    locale: str = "zh-TW"
    expect: str = ""                 # 預期行為描述
    image_urls: list[str] = field(default_factory=list)
    execution_mode: str = "data_chaining"
    source: str = "auto"             # auto / manual / replay
    source_conversation_id: str = "" # 原始對話 ID（回放時用）

class TestResult(Struct):
    scenario: str
    message: str
    expect: str
    locale: str
    status_code: int
    elapsed_sec: float
    reply: str = ""
    quick_replies: list = field(default_factory=list)
    is_switch_to_agent: bool = False
    usage: dict = field(default_factory=dict)
    iter_usages: list = field(default_factory=list)
    turns: list = field(default_factory=list)
    triggered_scenario: str = ""     # 實際觸發的 scenario（從 iter_usages 提取）
    tool_path: list[str] = field(default_factory=list)

class Evaluation(Struct):
    match: bool
    rating: str                      # A/B/C/D
    comment: str
    error_category: str = ""         # 見「錯誤分類」章節
    agent_perspective: str = ""      # B 評級時必填：站在 agent 角度分析為何未達 A
    suggestion: str = ""             # C/D 評級時必填：具體修正建議

class PromptContext(Struct):
    """從 DB 重建的完整 prompt 上下文"""
    system_prompt: str
    scenario_tool_notes: dict[str, str] = field(default_factory=dict)
    prompt_elements: dict = field(default_factory=dict)
```

---

## 3. DB 存取層 (`db.py`)

**直連 Neptune 的 PostgreSQL DB**，不依賴 Neptune 程式碼。

### 讀取

```python
class NeptuneDB:
    def __init__(self, dsn: str):
        """dsn 從環境變數或 .env 讀取"""

    async def fetch_bot_config(self, bot_id: str) -> dict:
        """
        查詢 bot 完整配置（單一 SQL，含 JOIN）：
        - ai_agents: bot_id, name, metadata
        - ai_llms: provider, model_name, temperature, max_tokens
        - ai_prompts + ai_prompt_templates: prompt_template, prompt_elements
        - ai_modules: quick_reply, transfer, csat 的 enabled 狀態
        - ai_troubleshoot_scenarios: tool_config JSONB
        """

    async def fetch_scenarios(self, bot_id: str) -> list[dict]:
        """
        撈取該 bot 所有 active scenario：
        SELECT s.id, s.name, s.tool_config, s.description,
               s.response_rules, s.triggers, s.priority
        FROM ai_troubleshoot_scenarios s
        JOIN ai_troubleshoot_templates t ON s.template_id = t.id
        JOIN ai_agents a ON t.agent_id = a.id
        WHERE a.bot_id = $1 AND s.is_active = true
        ORDER BY s.priority, s.id
        """

    async def fetch_all_bot_ids(self) -> list[dict]:
        """撈取所有有 active scenario 的 bot"""

    async def fetch_faq(self, bot_id: str) -> list[dict]:
        """
        撈取該 bot 的知識庫 FAQ：
        SELECT kt.id, kt.question, kt.answer, kt.locale, k.topic, k.sub_topic
        FROM knowledge_translations kt
        JOIN knowledges k ON kt.knowledge_id = k.id
        WHERE kt.bot_id = $1 AND k.status = 1
        """
```

---

## 4. 模組詳細設計

### 4.1 測試執行器 (`runner.py`)

透過 HTTP API call iALB 執行黑盒測試，零依賴 Neptune 程式碼。

```python
class TestRunner:
    def __init__(self, base_url: str, timeout: int = 120):
        """base_url = iALB URL, e.g. https://neptune-beta.internal"""
        self.base_url = base_url
        self.api_path = "/chat/api/v3/raccoon_ai/saas/chat"

    async def run_single(self, case: TestCase, bot_id: str) -> TestResult:
        """單次測試 → TestResult（含 tool_path 提取）"""

    async def run_batch(self, cases: list[TestCase], bot_id: str, concurrency: int = 10) -> list[TestResult]:
        """
        批量測試（自動分流）：
        - 單輪案例 → asyncio.gather + Semaphore 批次並發
        - 多輪案例 → 每個派獨立 LLM sub-agent 並發（Semaphore(5)）
          sub-agent 根據 branch_path 動態生成每輪用戶回覆
        """
```

**tool_path 提取邏輯**（從 response metadata）：

```python
iter_usages = response.get("metadata", {}).get("iter_usages", [])
tool_path = []
triggered_scenario = ""
for iu in iter_usages:
    for tn in iu.get("tool_names", []):
        tool_path.append(tn)
        if tn.startswith("scenario_"):
            triggered_scenario = tn
```

### 4.2 Prompt 重建 (`prompt_rebuilder.py`)

**核心設計：從 DB 資料重建 agent 實際接收的完整指令**

Neptune 的 prompt 由多層組裝：

| 層級 | DB 來源 | 注入方式 |
|------|---------|---------|
| System Prompt | `ai_agents` + `ai_llms` + `ai_prompts` + `ai_modules` | `role: system` |
| Scenario Tool Note | `ai_troubleshoot_scenarios.tool_config` | `role: developer`（優先級高於 system） |
| Prompt Elements | `ai_prompts.prompt_elements` | 填入 system prompt 模板 |

**API response 不包含 system prompt**，因此從 DB 資料離線重建：

```python
class PromptRebuilder:
    def __init__(self, db: NeptuneDB):
        self.db = db

    async def rebuild(self, bot_id: str) -> PromptContext:
        """從 DB 查詢所有配置，重建完整 prompt context"""
        bot_config = await self.db.fetch_bot_config(bot_id)
        scenarios = await self.db.fetch_scenarios(bot_id)
        return PromptContext(
            system_prompt=self._build_system_prompt(bot_config),
            scenario_tool_notes={s["name"]: self._build_tool_note(s) for s in scenarios},
            prompt_elements=bot_config.get("prompt_elements", {}),
        )

    def _build_system_prompt(self, bot_config: dict) -> str:
        """
        重建 system prompt（對照 Neptune processor._compose_system_prompt 邏輯）：
        - ## Role: agent_name + description + communication_style
        - ## Response Guidelines: conciseness, information integrity, natural framing
        - ## Transfer: transfer policy（if enabled）
        - ## Response Language: locale policy
        所有資訊來自 DB bot_config 查詢結果。
        """

    def _build_tool_note(self, scenario: dict) -> str:
        """
        重建 scenario tool_note（對照 Neptune scenario.py._build_tool_note 邏輯）：
        - response_rules → "--- RESPONSE RULES (MUST follow strictly) ---"
        - reference_data → "--- Reference Data ---"
        - response_templates
        所有資訊來自 DB tool_config JSONB。
        """
```

### 4.3 評鑑器 (`evaluator.py`)

FAQ 和 Scenario 使用**不同的評鑑 prompt**（均為英文），在獨立 LLM session 中透過 `read_test_result` + `save_evaluation` 工具逐筆評鑑。

- **Task 3A (FAQ)**：核心標準 — AI 回覆是否涵蓋 FAQ 標準答案的關鍵資訊
- **Task 3B (Scenario)**：核心標準 — 場景觸發、response_rules 遵守、agent 自定義 prompt 規範、多輪流程完整性

**共通產出欄位：** `rating` / `match` / `error_category` / `comment` / `agent_perspective`（B 限定）/ `suggestion`（C/D 限定）

完整 prompt 模板見 [`agent-eval-guidebook.md`](./agent-eval-guidebook.md) 的 Task 3A / Task 3B 章節。

**錯誤分類：**

| 類型 | 說明 |
|------|------|
| `scenario_mismatch` | 觸發了錯誤的場景 |
| `wrong_answer` | 回答內容錯誤或幻覺 |
| `incomplete_flow` | 流程不完整（如未收集完資訊就轉接） |
| `tool_failure` | 工具回傳錯誤或無結果 |
| `tone_mismatch` | 語氣不符品牌設定 |
| `prompt_violation` | 違反 agent 自定義 prompt 規範 |
| `prompt_conflict` | system prompt 與 scenario rules 的指令衝突 |
| `none` | 無錯誤（A/B 評級） |

### 4.4 Trace 可視化（整併在報告逐題詳細區塊）

不需要獨立的 trace_viewer 模組。報告的「逐題詳細」section 即 trace view：
- 每題展示 Q / A / Scenario / Tool Path / Resource / Tokens / 耗時
- 多輪案例展開每個 Turn 的 User / AI / Transfer / 耗時
- 詳見 guidebook 報告格式規範

### 4.5 測試案例生成 (`generator.py`)

三種自動出題來源：

```python
class TestCaseGenerator:
    def __init__(self, db: NeptuneDB, llm_api_key: str, llm_base_url: str, llm_model: str):
        ...

    async def from_faq(self, bot_id: str, per_answer: int = 3) -> list[TestCase]:
        """
        從 FAQ 的 A 反推 Q：
        1. DB 撈取該 bot 的知識庫 FAQ 答案
        2. LLM 為每條 FAQ 答案反推 N 個用戶可能的提問
        3. expect = FAQ 原始答案（用於比對 AI 回覆是否涵蓋）
        4. 題數 = FAQ 數量 × per_answer
        """

    async def from_scenarios(self, bot_id: str) -> list[TestCase]:
        """
        從 Scenario 出題（1:1 + 多輪多層分支全覆蓋）：
        1. DB 撈取所有 active scenario 的 tool_config
        2. 單輪場景（data_chaining / sop_only / transfer）：每個 scenario 產 1 題
        3. 多輪場景（collect_and_transfer）：
           a. LLM 分析 parameters + response_rules + response_templates
           b. 識別多層分支情境：
              - Layer 1: 觸發方式（明確要求 / 情緒觸發 / ...）
              - Layer 2: 資訊提供模式（一次給齊 / 分次 / 拒絕 / ...）
              - Layer 3: 異常情境（無效資料 / 中途切話題 / 修改 / ...）
              - Layer 4: 結束條件（正常轉接 / 放棄 / 超時 / ...）
           c. 展開所有有意義的路徑組合，每條產 1 個 TestCase
           d. 確保多層次情境完全覆蓋
        4. 題數 = 單輪場景數 + 多輪路徑組合數（自動計算）
        """

    async def from_scenario_single(self, bot_id: str, scenario_name: str) -> TestCase:
        """單題快速驗證：指定 scenario 產生 1 個測試問題"""
```

### 4.6 結果提取 — Resource 欄位

從 API response 提取參考 resource：

```python
def extract_resources(response: dict) -> list[dict]:
    """
    從 response 提取 AI 引用的知識庫/產品資料：
    - response.get("knowledges_source", [])  → 知識庫文章
    - response.get("products_source", [])    → 產品資料
    - response.get("links_source", [])       → 連結
    - response.get("agent_references", [])   → 原始工具引用
    每項包含 id, title/name, source_type
    """
```

### 4.7 Email 報告寄送

```python
async def send_report_email(
    to: list[str],
    subject: str,
    report_md: str,
    attachments: list[tuple[str, bytes]],  # (filename, content)
):
    """
    透過 SMTP 或 SES 寄送報告：
    - Body: Markdown 轉 HTML
    - 附件: JSON 結果檔
    """
```

### 4.8 真實工單回放（未來擴展）

> Demo scope 外。未來可從 CloudWatch / Langfuse / 手動 JSON 匯入真實對話紀錄做回放測試。

---

## 5. 單一入口 + LLM Guidebook

### 入口函式

```python
async def run_eval(env: str, agent_id: str, test_type: str, email: str | None = None):
    """
    單一入口，LLM 透過 tool calling 自動完成整個測試流程。

    Args:
        env: 環境 (production / staging / beta)
        agent_id: 品牌 bot ID
        test_type: 測試類型 (faq / scenario / all)
        email: 報告寄送 Email（可選）
    """
```

### LLM Guidebook

LLM 的行為由 `agent-eval-guidebook.md` 指導，作為 system prompt 注入。

**Guidebook 定義了：**
- 5 個 LLM Task（生成 FAQ 案例、生成 Scenario 案例、FAQ 評鑑、Scenario 評鑑、多輪 Sub-Agent）
- 2 個評鑑工具（`read_test_result`、`save_evaluation`）
- 3 種流程（faq / scenario / all）
- 多輪對話策略（分支路徑 → 對話決策）
- 報告格式規範（3 份 Markdown）+ `output_locale` 語言控制
- 錯誤處理規則

詳見：[`docs/agent-eval-guidebook.md`](./agent-eval-guidebook.md)

### 執行流程（以 `test_type=all` 為例）

```
run_eval(env="production", agent_id="ABC123", test_type="all", email="pm@example.com")
  ↓
0. [程式] fetch_agent_config(env, agent_id) → 撈配置

兩條獨立 pipeline 併發（asyncio.gather），各自走完生成→測試→評鑑→報告：

  ┌─── FAQ Pipeline ──────────────────────────────────────┐
  │ 1. [LLM Task 1]  generate_faq_cases                   │
  │ 2. [程式]        run_batch(faq_cases) → raw_faq.json   │
  │ 3. [LLM Task 3A] 逐筆評鑑 → eval_faq.json             │
  │ 4. [程式]        build_report("faq") → faq_report.md   │
  └────────────────────────┬───────────────────────────────┘
                           │
  ┌─── Scenario Pipeline ──┼──────────────────────────────┐
  │ 1. [LLM Task 2]  generate_scenario_cases               │
  │ 2. [程式]        run_batch(scenario_cases) → raw_sc.json│
  │ 3. [LLM Task 3B] 逐筆評鑑 → eval_scenario.json         │
  │ 4. [程式]        build_report("scenario") → sc_report.md│
  └────────────────────────┬───────────────────────────────┘
                           │
         兩條 pipeline 都完成後
                           ↓
  [程式] build_summary(faq_stats + scenario_stats) → summary.md
  [程式] send_email(attachments=[summary, faq_report, scenario_report])
```

### Tool 回傳格式

每個 test tool 回傳統一結構（JSON），最終由 `send_report` 轉為 **Markdown 報告 Email 寄送**：

```json
{
  "report_id": "rpt_20260318_143000_ABC123",
  "bot_id": "ABC123",
  "agent_name": "品牌客服",
  "total_cases": 50,
  "pass_count": 42,
  "pass_rate": 0.84,
  "rating_distribution": {"A": 30, "B": 12, "C": 5, "D": 3},
  "total_elapsed_sec": 125.3,
  "summary": "50 題中通過 42 題（84%）。主要問題：3 題場景誤判、5 題回答不完整。",
  "failures": [
    {
      "index": 7,
      "q": "退貨怎麼辦？",
      "a": "...",
      "scenario": "scenario_search",
      "tools": ["scenario_search", "search_unified"],
      "resources": [],
      "rating": "D",
      "error_category": "scenario_mismatch",
      "comment": "應觸發退貨場景但走了搜尋",
      "suggestion": "scenario_search 的 description 應加入排除退貨的條件"
    }
  ],
  "results": [ "...完整結果..." ]
}
```

### 最終產出：兩份 Markdown 報告 + Email

FAQ 和 Scenario 測試**分開產出獨立報告**，以 Email 附件寄送：

**附件 1：`faq_report_{bot_id}_{timestamp}.md`**

```markdown
# ABC123 品牌客服 — FAQ 測試報告

> 測試時間：2026-03-18 14:30 | 環境：production | 題數：50

## 總覽

| 題數 | 通過 | 通過率 | A  | B  | C | D |
|------|------|--------|----|----|---|---|
| 50   | 42   | 84%    | 30 | 12 | 5 | 3 |

## 逐題結果

| # | Q | A（摘要） | Scenario | Tool | Resource | 評級 | 評語 |
|---|---|-----------|----------|------|----------|------|------|
| 1 | 有什麼優惠？ | 目前有週年慶... | scenario_search | search_unified | kb-001 | A | 正確 |
| 2 | 退貨怎麼辦？ | 很抱歉... | scenario_search | search_unified | — | D | 場景誤判 |

## 錯誤分析與建議

| # | Q | 評級 | 錯誤類型 | 建議 |
|---|---|------|---------|------|
| 2 | 退貨怎麼辦？ | D | 場景誤判 | description 加入排除退貨 |
```

**附件 2：`scenario_report_{bot_id}_{timestamp}.md`**

```markdown
# ABC123 品牌客服 — Scenario 測試報告

> 測試時間：2026-03-18 14:35 | 環境：production | 題數：50（含多輪）

## 總覽

| 題數 | 通過 | 通過率 | A  | B  | C | D | 多輪 |
|------|------|--------|----|----|---|---|------|
| 50   | 45   | 90%    | 35 | 10 | 3 | 2 | 8    |

## 逐題結果

| # | Q | A（摘要） | Scenario | Tool | Resource | 評級 | Turns | 評語 |
|---|---|-----------|----------|------|----------|------|-------|------|
| 1 | 推薦面膜 | 以下是... | scenario_search | search_unified | pd-001 | A | 1 | 正確 |
| 8 | 我要轉真人 | 好的，請提供... | scenario_transfer | transfer | — | A | 3 | 完整收集後轉接 |

## 錯誤分析與建議

| # | Q | 評級 | 錯誤類型 | 建議 |
|---|---|------|---------|------|
| 5 | 查訂單進度 | C | 流程不完整 | parameters 加入 order_id 必填 |
```

### 環境變數

| 變數 | 用途 |
|------|------|
| `NEPTUNE_DB_DSN` | PostgreSQL 連線字串（只讀） |
| `NEPTUNE_API_HOST` | iALB URL |
| `OPENAI_API_KEY` | OpenAI API key（出題 + 評分） |
| `OPENAI_BASE_URL` | OpenAI API base URL |
| `OPENAI_MODEL` | 模型（預設 gpt-4.1） |
| `SMTP_HOST` / `SMTP_USER` / `SMTP_PASS` | Email 寄送 |

---

## 6. 報告輸出

每次測試產出 **3 份 Markdown 報告**，以 Email 附件寄送：

| 檔案 | 內容 |
|------|------|
| `summary_{bot_id}_{ts}.md` | 總覽：FAQ + Scenario 合併統計、錯誤排名、改善建議 |
| `faq_report_{bot_id}_{ts}.md` | FAQ 測試逐題明細 |
| `scenario_report_{bot_id}_{ts}.md` | Scenario 測試逐題明細（含多輪） |

### Summary 報告區塊

1. **測試總覽表**（FAQ / Scenario 分開統計 + 合計通過率）
2. **主要問題排名**（按 error_category 分組、數量、典型案例、改善建議）
3. **Bot 配置摘要**（provider, model, modules 狀態）

### FAQ / Scenario 報告區塊

1. **逐題結果表**（Q / A / Scenario / Tool / Resource / 評級 / 評語）
2. **錯誤分析與建議**（僅列 C/D 案例 + 具體修正建議）
3. **多輪對話展開**（Scenario 報告限定，展開每個 Turn）

---

## 7. API 合約參考

### Neptune Chat API 請求

```json
{
  "conversation_id": "test-{uuid}",
  "ticket_id": "test-{uuid}",
  "message_id": "test-{uuid}",
  "locale": "zh-TW",
  "bot_id": "{bot_id}",
  "mode": "response",
  "chat_history": [
    {"role": "user", "content": [{"type": "text", "text": "使用者訊息"}]}
  ],
  "enable_summary": false,
  "enable_multi_sub_agents": false
}
```

### Neptune Chat API 回應

```json
{
  "reply": "AI 回覆文字",
  "quick_replies": [{"text": "...", "title": "..."}],
  "switch_to_agent": false,
  "metadata": {
    "response_id": "resp_xxx",
    "usage": {
      "prompt_tokens": 11923,
      "completion_tokens": 602,
      "cached_tokens": 7936,
      "total_token_cost": 0.0465,
      "model": "gpt-5.2"
    },
    "iter_usages": [
      {
        "iteration": 0,
        "model": "gpt-5.2",
        "prompt_tokens": 2938,
        "completion_tokens": 27,
        "cached_tokens": 2816,
        "tool_names": ["scenario_search"]
      }
    ]
  }
}
```

### DB tool_config JSONB 結構

```json
{
  "name": "scenario_search",
  "description": "General-purpose knowledge and product search...",
  "execution_mode": "data_chaining",
  "parameters": {
    "query": {"type": "string", "description": "..."}
  },
  "response_rules": ["rule 1", "rule 2"],
  "response_templates": {},
  "reference_data": [],
  "api_sequence": [
    {"order": 1, "tool_name": "search_unified", "params_map": {"queries": ["{{query}}"]}}
  ]
}
```

---

## 8. 實作順序

| 順序 | 模組 | 說明 | 複雜度 |
|------|------|------|--------|
| 1 | `models.py` | 資料結構定義 | 低 |
| 2 | `db.py` | DB 連線 + 只讀查詢 | 中 |
| 3 | `generator.py` | LLM Task 1+2：測試案例生成（FAQ A→Q / Scenario 分支） | 中 |
| 4 | `runner.py` | HTTP API 測試執行器（含多輪）+ 存 JSON | 中 |
| 5 | `prompt_rebuilder.py` | 從 DB 重建完整 prompt context | 中 |
| 6 | `evaluator.py` | LLM Task 3A+3B：逐筆評鑑（含 read/save 工具） | 高 |
| 7 | `report.py` | 3 份 Markdown 報告生成 | 中 |
| 8 | `email.py` | Email 寄送 | 低 |
| 9 | `main.py` | `run_eval()` 入口 + 4 階段編排 | 中 |

---

## 9. Neptune DB 參考（只讀查詢用）

| 表 | 關鍵欄位 | 用途 |
|----|---------|------|
| `ai_agents` | bot_id, name, metadata | Bot 識別 |
| `ai_llms` | provider, model_name, temperature, max_tokens | LLM 配置 |
| `ai_prompts` | prompt_elements, prompt_template_id | Prompt 配置 |
| `ai_prompt_templates` | prompt_template, default_prompt_elements | 模板 |
| `ai_troubleshoot_scenarios` | tool_config (JSONB), name, is_active, priority | 場景配置 |
| `ai_troubleshoot_templates` | agent_id | 場景模板關聯 |
| `ai_modules` | ai_moduleable_type, enabled, config | 模組開關 |
| `bot_configs` | communication_style, description, welcome_message | Bot 設定 |

---

## 10. 驗證方式

1. `run_eval(env, bot_id, "faq")` → 確認 DB 撈 FAQ + LLM 生成 Q + API call + 逐筆評鑑 + 報告
2. `run_eval(env, bot_id, "scenario")` → 確認 scenario 分支展開 + 多輪測試 + 逐筆評鑑 + 報告
3. `run_eval(env, bot_id, "all")` → 確認 FAQ + Scenario 併發 + 3 份報告 + Email 寄送
4. 確認報告每題包含 Q / A / Scenario / Tool / Resource / 評級 / 評語
5. 確認 B 評級有 `agent_perspective`，C/D 有 `suggestion`
6. 確認多輪案例展開所有 turns，`branch_path` 正確標記

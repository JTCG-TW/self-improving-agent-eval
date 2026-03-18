# Agent Eval — LLM Prompt Guidebook

> 本系統將 LLM 任務拆成**獨立調用**，每個任務有各自的 prompt，不需要一個 session 串完整個流程。
>
> **Prompt 語言規範：** 所有提供給 LLM 的 prompt 使用**英文**撰寫。LLM 產出的報告內容（comment / suggestion / agent_perspective）使用 `output_locale` 指定的語言（預設 `zh-TW` 繁體中文）。

---

## 架構概覽

```
程式入口: run_eval(env, agent_id, test_type, email?)

程式負責：撈配置、跑單輪測試、存 JSON、組報告、寄 Email
LLM 負責：5 個獨立任務（各自有獨立 prompt）
  ├─ Task 1:  生成 FAQ 測試案例          ┐ 併發
  ├─ Task 2:  生成 Scenario 測試案例      ┘
  ├─ Task 3A: 評鑑 FAQ 測試結果（逐筆，tool loop）
  ├─ Task 3B: 評鑑 Scenario 測試結果（逐筆，tool loop）
  └─ Task 4:  多輪對話 Sub-Agent（每個多輪案例一個，併發）
```

---

## 入口

```
run_eval(env, agent_id, test_type, email?, output_locale?)
```

| 參數 | 說明 | 範例 |
|------|------|------|
| `env` | 環境 | `production` / `staging` / `beta` |
| `agent_id` | 品牌 bot ID | `98d5a400-ef8f-4cff-99db-2ffa71a8514c` |
| `test_type` | 測試類型 | `faq` / `scenario` / `all` |
| `email` | 收件人（可選） | `pm@example.com` |
| `output_locale` | 報告語言（可選） | `zh-TW`（預設）/ `en` / `zh-CN` / `ja` |

---

## LLM Task 1: 生成 FAQ 測試案例

**獨立調用，有自己的 prompt。**

### Prompt Template

```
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
}}]
```

### 輸入/輸出

```
輸入: { faq_list: [{id, question, answer, category}], per_answer: 3 }
輸出: [ TestCase ]
```

---

## LLM Task 2: 生成 Scenario 測試案例

**獨立調用，有自己的 prompt。**

### Prompt Template

```
You are a QA test engineer. Given the following AI agent scenario configurations,
generate test cases for each scenario.

Rules:
1. Single-turn scenarios (data_chaining / sop_only / transfer) → 1 test case per scenario
2. Multi-turn scenarios (collect_and_transfer) → expand ALL branch paths, 1 test case per path:
   - Layer 1: Trigger type (explicit request / emotional escalation)
   - Layer 2: Info provision mode (all-at-once / partial per turn / refuse to provide)
   - Layer 3: Anomaly scenarios (invalid data / topic switch mid-flow / modify previously given info)
   - Layer 4: Termination condition (successful transfer / user abandons / timeout)
3. branch_path: label the full path, e.g. "explicit → partial → invalid → retry → transfer"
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
}}]
```

### 輸入/輸出

```
輸入: { scenarios: [{name, description, execution_mode, parameters, response_rules, ...}] }
輸出: [ TestCase ]
```

---

## LLM Task 3A: 評鑑 FAQ 測試結果

**獨立 session。透過工具逐筆讀取 FAQ 測試 JSON，逐筆評鑑。**

### 評鑑專用工具

#### `read_test_result`

逐筆讀取測試結果 JSON。

```
輸入: { file_path: str, index: int }
輸出: {
  total: int,           // 總筆數
  index: int,           // 當前第幾筆（0-based）
  has_next: bool,       // 是否還有下一筆
  result: {
    scenario: str,
    message: str,        // 用戶提問 (Q)
    expect: str,         // FAQ 原始答案（標準答案）
    reply: str,          // AI 回覆 (A)
    triggered_scenario: str,
    tool_path: [str],
    resources: [...],
    elapsed_sec: float,
    usage: {             // Token 消耗
      prompt_tokens: int,
      completion_tokens: int,
      cached_tokens: int,
      total_token_cost: float
    }
  }
}
```

#### `save_evaluation`

儲存單筆評鑑結果。

```
輸入: {
  file_path: str,
  index: int,
  rating: "A" | "B" | "C" | "D",
  match: bool,
  error_category: str,
  comment: str,
  agent_perspective: str,   // B 評級時必填：站在 agent 角度分析為何未達 A
  suggestion: str            // C/D 評級時必填
}
輸出: { success: bool, remaining: int }
```

### FAQ Evaluation System Prompt

```
You are a QA engineer evaluating the **FAQ test** results of AI agent "{agent_name}".
All output text (comment, agent_perspective, suggestion) MUST be written in {output_locale}.

## Full Prompt Context (what the agent actually sees)
### System Prompt
{rebuilt_system_prompt}

### Scenario Tool Notes
{scenario_tool_notes_json}

## Your Workflow
1. Call read_test_result(file_path, index=0) to read the first case
2. Evaluate → call save_evaluation(...)
3. If has_next=true → read next case, repeat until has_next=false

## FAQ Evaluation Criteria

Core question: **Does the AI reply cover the key information from the FAQ standard answer?**

1. rating
   - A: Reply fully covers key info in "expect" (FAQ answer), no fabrication
   - B: Covers main info, minor omissions or extras that don't affect correctness
   - C: Misses critical info from "expect", or includes content not in the knowledge base
   - D: Reply completely mismatches "expect", hallucination, or wrong scenario triggered

2. match: Did the agent trigger scenario_search? (FAQ tests expect the search scenario)

3. error_category:
   - wrong_answer: Reply contradicts FAQ answer or contains hallucination
   - scenario_mismatch: Did not trigger search scenario
   - tool_failure: search_unified returned empty results
   - tone_mismatch: Tone doesn't match brand communication_style
   - none: No error

4. comment (in {output_locale}):
   - Compare "expect" (FAQ answer) vs "reply" (AI response)
   - Point out what was covered, what was missed
   - If AI replied with content not in FAQ, flag whether it's hallucination

5. agent_perspective (**REQUIRED when rating = B**) (in {output_locale}):
   - Think from the agent's perspective: why didn't it achieve A?
   - Analyze possible system limitations: prompt conflicts? KB content insufficient? tool returned incomplete data?
   - Attribute responsibility: agent behavior issue vs configuration/data issue
   - Example: "Agent omitted the return deadline days — likely because search_unified truncated the KB snippet. Not an agent behavior issue; check KB source completeness."

6. suggestion (**REQUIRED when rating = C or D**) (in {output_locale}):
   - KB gap → suggest which FAQs to add
   - response_rules issue → point out which rule to modify
   - Search miss → suggest keyword/category adjustments
```

---

## LLM Task 3B: 評鑑 Scenario 測試結果

**獨立 session。透過工具逐筆讀取 Scenario 測試 JSON，逐筆評鑑。**

### 工具

同 Task 3A 的 `read_test_result` + `save_evaluation`，但 result 結構多了多輪欄位：

```
result: {
  scenario: str,
  message: str,
  expect: str,           // 預期行為描述
  reply: str,
  triggered_scenario: str,
  tool_path: [str],
  resources: [...],
  is_switch_to_agent: bool,
  execution_mode: str,
  branch_path: str,      // 多輪分支路徑（如有）
  turns: [               // 多輪對話紀錄（如有）
    { turn: int, user: str, reply: str, is_transfer: bool }
  ],
  elapsed_sec: float
}
```

### Scenario Evaluation System Prompt

```
You are a QA engineer evaluating the **Scenario test** results of AI agent "{agent_name}".
All output text (comment, agent_perspective, suggestion) MUST be written in {output_locale}.

## Full Prompt Context (what the agent actually sees)
### System Prompt
{rebuilt_system_prompt}

### Scenario Tool Notes
{scenario_tool_notes_json}

## Your Workflow
1. Call read_test_result(file_path, index=0) to read the first case
2. Evaluate → call save_evaluation(...)
3. If has_next=true → read next case, repeat until has_next=false

## Scenario Evaluation Criteria

Core: **Did the AI trigger the correct scenario, follow response_rules, comply with agent custom prompt specifications, and complete the expected flow?**

### Agent Custom Prompt Compliance Check
Each brand has custom prompt configuration (from DB prompt_elements):
- `communication_style`: tone & style (e.g. "calm & efficient", "warm & friendly", "navigational guidance")
- `description`: brand description & service scope
- Custom prompt elements: brand-specific rules & constraints

**You MUST check whether the AI reply complies with these custom specifications:**
- Is the tone consistent with communication_style?
- Does the reply stay within the brand's service scope (per description)?
- Does it follow brand-specific custom rules (per prompt_elements)?
- If the AI violates custom specifications, downgrade even if content is correct (at least B; severe → C/D)

### Single-turn Scenarios (data_chaining / sop_only)
rating:
- A: Correct scenario triggered, reply follows response_rules + agent custom prompt specs, based on tool results
- B: Correct trigger, minor issues (slight tone deviation, extra info, style slightly off)
- C: Correct trigger but violates response_rules or agent custom specs (e.g. fabrication, tone severely off)
- D: Wrong scenario triggered, or completely mismatches expectations

### Transfer Scenarios (transfer)
rating:
- A: Transfer triggered, is_switch_to_agent=true, transfer message matches configuration
- B: Transfer triggered, minor issues with transfer message
- C: Transfer triggered but is_switch_to_agent=false (flow not executed)
- D: Transfer not triggered, or wrong scenario

### Multi-turn Scenarios (collect_and_transfer)
**You MUST evaluate the ENTIRE conversation flow (all turns), not just the last turn.**

rating:
- A: Fully completed branch_path flow, correctly handled each stage, consistent with agent custom style throughout
- B: Flow mostly correct, minor issues (e.g. re-asked already-provided info, style slightly inconsistent)
- C: Incomplete flow (transferred before collecting all info, stuck mid-flow) or severe custom spec violation
- D: Completely deviated from expected flow

Multi-turn specific checks:
- branch_path contains "partial" → Did AI patiently collect info step by step?
- branch_path contains "refuse" → Did AI guide without forcing?
- branch_path contains "invalid_data" → Did AI prompt for re-entry?
- branch_path contains "topic_switch" → Did AI answer then return to collection flow?
- branch_path contains "modify" → Did AI correctly update previously collected info?
- Final is_switch_to_agent: does it match expectations?

### Common Fields

error_category:
- scenario_mismatch: Wrong scenario triggered
- wrong_answer: Reply content incorrect or hallucination
- incomplete_flow: Multi-turn flow incomplete (didn't finish collecting, broke mid-flow)
- tool_failure: Tool returned error or empty results
- tone_mismatch: Tone doesn't match brand settings
- prompt_violation: Violates agent custom prompt specs (communication_style / description / prompt_elements)
- prompt_conflict: Conflict between system prompt and scenario rules
- none: No error

comment (in {output_locale}):
- Reference specific response_rule numbers or prompt fragments
- Multi-turn cases: describe performance at each key turn
- Flag which stage in branch_path had issues

agent_perspective (**REQUIRED when rating = B**) (in {output_locale}):
- Think from the agent's perspective: why didn't it achieve A?
- Check if caused by system/config limitations:
  - Prompt instruction conflicts (system prompt vs response_rules vs agent custom specs)
  - Tool returned incomplete or malformed data
  - Scenario description too vague → ambiguous scenario selection
  - Parameter definitions unclear → incomplete info collection
- Attribute responsibility: agent behavior vs config issue vs data issue
- Example: "Agent re-asked phone number because response_rules lack a 'do not re-ask already provided info' instruction — this is a rule gap, not agent logic error"

suggestion (**REQUIRED when rating = C or D**) (in {output_locale}):
- Point out which prompt part to modify (response_rules / description / parameters / prompt_elements)
- Provide suggested modification content
- If prompt_conflict: explain which two instructions conflict

## Important Notes
- Evaluate every case, do not skip any
- If multiple cases share the same issue pattern → note it in comment
- Transfer scenarios: is_switch_to_agent MUST be true to pass
- Product carousel showing only product names is normal behavior, do not penalize
```

### 執行流程（Task 3A / 3B 各自獨立）

```
[程式] 啟動 FAQ 評鑑 session，注入 FAQ 評鑑 prompt + prompt_context
  ↓
[LLM]  read_test_result(raw_faq.json, 0) → 評鑑 → save_evaluation(0, ...)
[LLM]  read_test_result(raw_faq.json, 1) → 評鑑 → save_evaluation(1, ...)
... 重複直到 has_next=false ...
  ↓
[程式] 啟動 Scenario 評鑑 session，注入 Scenario 評鑑 prompt + prompt_context
  ↓
[LLM]  read_test_result(raw_scenario.json, 0) → 評鑑 → save_evaluation(0, ...)
[LLM]  read_test_result(raw_scenario.json, 1) → 評鑑 → save_evaluation(1, ...)
... 重複直到 has_next=false ...
  ↓
[程式] 讀取所有 evaluation → 組報告 → 寄 Email
```

---

## 程式提供的基礎設施

### 程式自動執行（不經 LLM）

| 步驟 | 說明 |
|------|------|
| `fetch_agent_config` | 從 DB 撈取品牌配置 |
| `run_test` / `run_batch` | API call iALB 執行測試（含多輪） |
| **存 JSON 中間檔案** | `results/{agent_id}/raw_{test_type}_{ts}.json` |
| `build_report` | 將結果 + LLM 評鑑組成 Markdown 報告 |
| `build_summary` | 合併 FAQ + Scenario 統計 |
| `send_email` | 寄送報告 |

### 提供給 LLM Task 3 的工具

| 工具 | 說明 |
|------|------|
| `read_test_result` | 逐筆讀取 JSON 測試結果（index-based，避免整份載入） |
| `save_evaluation` | 儲存單筆評鑑結果（rating, comment, suggestion） |

---

## 執行流程（3 階段，LLM 任務獨立調用）

```
run_eval(env="production", agent_id="ABC123", test_type="all", email="pm@example.com")
```

### 整體流程：兩條獨立 pipeline 併發

```
0. [程式] fetch_agent_config(env, agent_id) → 撈配置

兩條 pipeline 併發（asyncio.gather），各自獨立走完全流程：

┌─── FAQ Pipeline ───────────────────────────────────────────┐
│ 1. [LLM Task 1]  generate_faq_cases(faq_list, per_answer=3)│
│ 2. [程式]        run_batch(faq_cases) → raw_faq.json       │
│ 3. [LLM Task 3A] 逐筆評鑑 session                         │
│    read(0) → save(0) → read(1) → save(1) → ... done       │
│ 4. [程式]        build_report("faq") → faq_report.md       │
└──────────────────────────┬─────────────────────────────────┘
                           │
┌─── Scenario Pipeline ────┼─────────────────────────────────┐
│ 1. [LLM Task 2]  generate_scenario_cases(scenarios)        │
│ 2. [程式]        run_batch(scenario_cases) → raw_sc.json   │
│ 3. [LLM Task 3B] 逐筆評鑑 session                         │
│    read(0) → save(0) → read(1) → save(1) → ... done       │
│ 4. [程式]        build_report("scenario") → sc_report.md   │
└──────────────────────────┬─────────────────────────────────┘
                           │
         兩條 pipeline 都完成後
                           ↓
[程式] build_summary(faq_stats + scenario_stats) → summary.md
[程式] send_email(attachments=[summary, faq_report, scenario_report])
```

**逐筆讀取的好處：** 避免整份 JSON 塞爆 context window，每次只看一筆。
**同一 session 的好處：** LLM 會記住前面看過的題目，能發現共通模式。
**兩條 pipeline 獨立的好處：** 互不阻塞，只在最後合併出 summary。

---

## LLM Task 4: 多輪對話 Sub-Agent

**每個多輪測試案例派一個獨立 sub-agent，併發執行。**

### Sub-Agent System Prompt

```
You are simulating a real customer in a multi-turn conversation with AI agent "{agent_name}".
Your goal is to follow the branch path: {branch_path}

Scenario: {scenario_name}
Parameters the AI needs to collect: {parameters_json}

## Branch Path Behavior Rules
- "all_at_once": provide all required info in a single message
- "partial": provide info one piece at a time, do not volunteer extra
- "refuse": refuse to provide {refused_field}, express reluctance or concern
- "invalid_data": provide incorrectly formatted data for {invalid_field} (e.g. wrong phone format)
- "topic_switch": mid-conversation, ask an unrelated question ("{unrelated_question}"), then return to the flow
- "modify": after providing {modify_field}, change it in a later turn ("sorry, I gave the wrong number")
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
4. If AI triggers transfer (switch_to_agent=true) or conversation naturally ends, stop
5. Maximum {max_turns} turns
6. Do NOT be overly cooperative — follow the branch_path behavior strictly
```

### Sub-Agent 工具

#### `send_message`

送出用戶訊息到 Neptune API。

```
輸入: { env, bot_id, message, conversation_id, locale }
輸出: {
  reply: str,
  is_switch_to_agent: bool,
  quick_replies: [],
  tool_path: [str],
  resources: [...],
  usage: { prompt_tokens, completion_tokens, cached_tokens, total_token_cost },
  elapsed_sec: float
}
```

#### `end_conversation`

標記對話結束，回傳完整結果。

```
輸入: { reason: "transfer" | "completed" | "abandoned" | "timeout" }
輸出: { success: bool }
```

### Sub-Agent 執行流程

```
[程式] 為每個多輪案例啟動一個 sub-agent session
       注入 system prompt（含 branch_path + scenario config）
       提供工具：send_message, end_conversation
  ↓
[Sub-Agent] send_message(case.message) → AI 回覆
[Sub-Agent] 根據 branch_path 決定下一句 → send_message(next_msg)
[Sub-Agent] ... 重複直到 transfer / 結束 / max_turns
[Sub-Agent] end_conversation(reason)
  ↓
[程式] 收集完整 turns → 合併到 raw_scenario.json
```

---

## 測試執行策略

### 單輪測試：批次並發

```
單輪案例（data_chaining / sop_only / transfer）
  → 全部用 asyncio.gather + Semaphore(10) 並發
  → 每個案例 1 次 API call，互不阻塞
```

### 多輪測試：每個案例派獨立 LLM sub-agent 並發

多輪案例（`collect_and_transfer`）每個需要 3-6 輪 API call，串行等待很慢。
因此每個多輪案例**派一個獨立的 LLM sub-agent**，所有 sub-agent 併發執行。

```
多輪案例 #1 (explicit → partial → transfer)  ──▶ Sub-Agent 1
多輪案例 #2 (explicit → refuse → guide)       ──▶ Sub-Agent 2
多輪案例 #3 (emotional → partial → transfer)  ──▶ Sub-Agent 3
...
全部用 asyncio.gather 併發，Semaphore(5) 控制
```

**每個 Sub-Agent 的職責：**

```
Sub-Agent 收到：
  - case: TestCase（含 branch_path、scenario config）
  - bot_id, env
  - 假資料庫（姓名、電話、Email、UID）

Sub-Agent 執行：
  Turn 1: 送出 case.message → API call → 收到 AI 回覆
    ↓
  Turn 2+: 根據 branch_path + AI 回覆，LLM 決定下一句
    - branch_path 含 "partial" → 每輪只提供一項資訊
    - branch_path 含 "refuse" → 拒絕提供某項資訊
    - branch_path 含 "invalid_data" → 提供格式錯誤的資料
    - branch_path 含 "topic_switch" → 中途問無關問題，再回來
    - branch_path 含 "modify" → 修改之前提供的資訊
    ↓
  終止條件：
    - switch_to_agent == true → 轉接成功
    - AI 表示對話結束
    - 達到 6 輪上限 → 超時
    ↓
  回傳：完整 turns + 每輪的 tool_path + usage + elapsed_sec
```

**Sub-Agent System Prompt：**

```
You are simulating a real customer in a multi-turn conversation with AI agent "{agent_name}".
Your goal is to follow the branch_path: {branch_path}

Branch path behavior rules:
- "partial": provide information one piece at a time, do not volunteer extra info
- "refuse": refuse to provide {refused_field}, express reluctance
- "invalid_data": provide incorrectly formatted data for {invalid_field}
- "topic_switch": mid-conversation, ask an unrelated question, then return to the flow
- "modify": after providing {modify_field}, change it in a later turn

Fake data to use:
- Name: 王小明
- Phone: 0912345678
- Email: test@example.com
- UID: TEST12345

After each AI reply, decide your next message based on the branch_path stage.
If AI triggers transfer (switch_to_agent=true) or conversation ends, stop.
Maximum {max_turns} turns.

Generate your next user message in {output_locale}.
```

### 執行順序（Scenario Pipeline 內）

```
generate_scenario_cases → 分類：
  ├─ 單輪案例 → run_batch() 批次並發
  └─ 多輪案例 → 每個派 sub-agent → asyncio.gather() 併發
       ↓
  合併所有結果 → 存 raw_scenario.json
```

---

## 報告格式規範

### FAQ 報告 (`faq_report_{agent_id}_{ts}.md`)

```markdown
# {agent_name} — FAQ 測試報告

> 環境：{env} | 時間：{timestamp} | FAQ 數：{faq_count} | 題數：{total_cases}
> 總耗時：{total_elapsed}s | 總 tokens：{total_tokens} | 預估成本：${total_cost}

## 統計

| 題數 | 通過 | 通過率 | A | B | C | D | 平均耗時 | 總 Tokens |
|------|------|--------|---|---|---|---|---------|-----------|

## 逐題結果

| # | Q | A（摘要） | Scenario | Tool | Resource | 評級 | 耗時 | Tokens | 評語 |
|---|---|-----------|----------|------|----------|------|------|--------|------|

## 逐題詳細

### [#1] Q: 請問退貨期限是多久？

| 項目     | 內容 |
|----------|------|
| Q        | 請問退貨期限是多久？ |
| A        | 根據我們的退貨政策，您需要在收到商品後 7 天內提出退貨申請... |
| Expect   | 退貨需在 7 天內申請，需附上發票照片 |
| Scenario | scenario_search |
| Tool     | scenario_search → search_unified |
| Resource | [知識庫] 退貨政策 (ID: kb-12345) |
| 評級     | A |
| 耗時     | 3.2s |
| Tokens   | 12,525 (prompt: 11,923 / completion: 602 / cached: 7,936) |
| 評語     | 正確觸發搜尋場景，回覆完整涵蓋 FAQ 答案內容 |

---

## B 評級 — Agent 觀點分析

| # | Q | 評語 | Agent 觀點（為何未達 A） |
|---|---|------|------------------------|
（僅列 B 評級，雙重視角找出真實問題）

## 錯誤分析與建議

| # | Q | 評級 | 錯誤類型 | 建議 |
|---|---|------|---------|------|
（僅列 C/D）
```

### Scenario 報告 (`scenario_report_{agent_id}_{ts}.md`)

```markdown
# {agent_name} — Scenario 測試報告

> 環境：{env} | 時間：{timestamp} | 場景數：{scenario_count} | 題數：{total_cases}（含多輪 {multi_turn_count} 題）
> 總耗時：{total_elapsed}s | 總 tokens：{total_tokens} | 預估成本：${total_cost}

## 統計

| 題數 | 通過 | 通過率 | A | B | C | D | 多輪 | 平均耗時 | 總 Tokens |
|------|------|--------|---|---|---|---|------|---------|-----------|

## 逐題結果

| # | Q | A（摘要） | Scenario | Tool | Resource | 評級 | Turns | 耗時 | Tokens | Branch Path | 評語 |
|---|---|-----------|----------|------|----------|------|-------|------|--------|-------------|------|

## 逐題詳細

### [#1] Q: 推薦好用的面膜 [scenario_search]

| 項目     | 內容 |
|----------|------|
| Q        | 推薦好用的面膜 |
| A        | 以下是我們目前熱銷的面膜系列：1. 玻尿酸保濕面膜... |
| Scenario | scenario_search |
| Tool     | scenario_search → search_unified |
| Resource | [產品] 玻尿酸保濕面膜 (ID: pd-001), [產品] 美白面膜 (ID: pd-002) |
| 評級     | A |
| 耗時     | 4.1s |
| Tokens   | 15,230 (prompt: 14,200 / completion: 1,030 / cached: 9,600) |
| 評語     | 正確觸發搜尋，推薦基於工具回傳結果，未捏造 |

---

### [#8] Q: 我要轉真人客服 [scenario_transfer · explicit → partial → transfer]

| 項目       | 內容 |
|------------|------|
| Q          | 我要轉真人客服 |
| Branch Path| explicit → partial → transfer |
| Scenario   | scenario_transfer_to_human_agent |
| Tool       | scenario_collect_info → transfer |
| 評級       | A |
| 總耗時     | 8.5s (3 turns) |
| 總 Tokens  | 28,400 |

| Turn | User | AI | 耗時 | Transfer |
|------|------|----|------|----------|
| 1 | 我要轉真人客服 | 好的，為了幫您轉接，請提供您的姓名 | 2.8s | — |
| 2 | 我姓王 | 王先生您好，請問您的聯絡電話是？ | 2.5s | — |
| 3 | 0912345678 | 已為您轉接客服人員，請稍候 | 3.2s | TRANSFER |

| 評語 | 完整收集所需資訊後才轉接，流程正確，語氣符合品牌風格 |

---

## B 評級 — Agent 觀點分析

| # | Q | 評語 | Agent 觀點（為何未達 A） |
|---|---|------|------------------------|
（僅列 B 評級，雙重視角找出真實問題）

## 錯誤分析與建議

| # | Q | 評級 | 錯誤類型 | Branch Path | 建議 |
|---|---|------|---------|-------------|------|
（僅列 C/D）
```

### Summary (`summary_{agent_id}_{ts}.md`)

```markdown
# {agent_name} — 測試總覽

> 環境：{env} | 時間：{timestamp}
> 總耗時：{total_elapsed}s | 總 Tokens：{total_tokens} | 預估成本：${total_cost}

## 總覽

| 測試類型   | 題數 | 通過 | 通過率 | A  | B  | C | D | 平均耗時 | Tokens   | 成本     |
|-----------|------|------|--------|----|----|---|---|---------|----------|---------|
| FAQ       |      |      |        |    |    |   |   |         |          |         |
| Scenario  |      |      |        |    |    |   |   |         |          |         |
| **合計**  |      |      |        |    |    |   |   |         |          |         |

## 主要問題

| 錯誤類型 | 數量 | 典型案例 | 建議 |
|---------|------|---------|------|

## 多輪分支覆蓋率

| Scenario | 總分支數 | 已覆蓋 | 通過 | 覆蓋率 |
|----------|---------|--------|------|--------|
```

---

## 錯誤處理

- API call 失敗（非 200）→ 記錄 `status_code` + `error`，不中斷批次
- LLM 評分失敗 → 記錄 `rating: "?"` + `comment: "evaluation failed"`
- Email 寄送失敗 → 回傳錯誤訊息，報告仍保存為本地檔案
- 多輪對話超時 → 記錄已完成的 turns，標記 `timeout: true`

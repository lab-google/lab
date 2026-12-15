# LAB

版本：v0.5 | 狀態：三輪交叉審查收斂，可凍結 P0–P1 規格並啟動純引擎實作

> **歷輪修訂導覽**：v0.2 → v0.3 重構見第 0 節；v0.4 第二輪審查修正見第 15 節；**v0.5 最新第三輪審查、前後章節一致性對齊與 P0–P1 形式編碼細則見第 16 節**。與前輪不一致時，以最新審查結論與已對齊之主文為準。

---

## 0. 可行性評估與前輪修訂意見

### 0.1 整體可行性結論

| 評估維度 | 評價 | 說明與風險判讀 |
| --- | --- | --- |
| **核心架構方向** | **高可行性（正確）** | 「神經符號分離 + 三態邏輯 (`TRUE/FALSE/UNKNOWN`) + 雙時間軸」是本計畫值得優先驗證的高風險規則推理架構，能有效隔離 LLM 幻覺。 |
| **v0.2 原規劃執行風險** | **偏高（範圍過大）** | 原案同時啟動「自主探索爬蟲、OCR/VLM 解析、超圖、三層異質求解器、自動補查閉環」並假設跑在「本機開源模型 + GitHub Actions」，極易在形成端到端閉環前失控。 |
| **v0.3 修訂後可行性** | **具可驗證性，實際可行性待測** | 將路線收斂為「**先無 LLM/爬蟲的純推理引擎盲測閉環 (P0–P1)** → **單一高結構化來源 (P2)** → **靶向解析與最小假設補查 (P3+)**」，並分離計算面與 CI 面，可落地性大幅提升。 |

### 0.2 邏輯與演算法調整（必改項目）

1. **反轉「先搜尋、後求解」管線，改為「可達性預篩 → 聯合有界規劃求解」**：
   - *v0.2 問題*：先以 Beam Search / MCTS 生成抽象動作序列，再交給 CP-SAT 解數值，會因序列階段看不到累積額度、時間延遲 (`settlement_latency`) 與資源守恆而產生大量無效路徑或啟發式漏解。
   - *v0.3 修正*：在有界步數（$T = 2\text{–}6$）內，先用圖可達性與目標反向依賴（Cone-of-Influence）將規則庫從數千條預篩至相關子集（$O(10^2)$ 條），再將「動作選擇」與「數值／資源／時間分配」**聯合編碼進單一時間展開（Time-Expanded）的 CP-SAT 或 Z3 模型**一次求解。Beam Search / 巨集動作搜尋僅在剪枝後子圖超過門檻（如 $>300$ 個轉移或 $T > 8$）時作為外層分解器。
2. **精確定義 Z3 的三種驗證職責，避免與獨立模擬器重疊**：
   - 具體見證（witness）的逐步資源守恆與數值檢查交由**獨立 Python 模擬器**（直接直譯 Rule IR AST，$O(T)$ 微秒級完成，不與 CP-SAT 共享編碼）。
   - **Z3 反例檢查**專注於三件事：(a) **參數魯棒性驗證**（在 `uncertainty_bounds` 區間內是否存在使計畫失效的外部參數反例 $\exists u \in U: \neg \text{Safe}(w, u)$）；(b) **小規模雙求解器差分測試**（CP-SAT vs Z3 編碼一致性）；(c) **規則庫內部矛盾檢查**。
3. **將 `UNKNOWN` 連結為「最小缺失假設集（Abductive Hitting Set）」**：
   - *v0.2 問題*：若允許任意擴散補查所有 `UNKNOWN` 條件，抓取與模型成本會爆炸。
   - *v0.3 修正*：求解器區分 **Strict Mode**（`UNKNOWN` 條件一律禁用）與 **Abductive Mode**（為每個 `UNKNOWN` 前提配一個布林假設開關 $a_p$，目標函數優先最小化 $\sum w_p a_p$）。只有進入「可行候選解之最小假設集」的條件，才送入證據補查迴圈。
4. **補齊「例外／優先順序（Defeasible Rules）」與「全域硬禁止（Hard Invariants）」語意**：
   - 在編譯階段（Compile）即依據 `priority` / `overrides` 展開 Catala 式階層預設條件（僅在已確認適用性與優先關係、且例外圖無循環時展開；三態語意見第 15 節），避免例外規則與一般規則並存時造成假性 `UNSAT`；法定或契約禁止則編譯為跨所有時間步 $t$ 的狀態與累積事件不變量。
5. **以「雙分型資源－動作圖（Bipartite Petri Net）」取代抽象超圖**：
   - NetworkX 不原生支援有向超圖。將多輸入、多輸出、同步條件的動作直接建模為「動作節點 ↔ 資源／狀態節點」的雙分圖（SQLite 關聯表 + `rustworkx` / 二分 NetworkX 演算法），更貼合資源守恆與編譯需求。

### 0.3 工具與基礎設施調整

| 模組 | v0.2 原案 | v0.3 調整建議 | 調整理由 |
| --- | --- | --- | --- |
| **運算與 CI 分離** | GitHub Actions + 本機開源模型混談 | **CI 與推論計算面嚴格分離** | GitHub Actions 免費 runner 無 GPU；CI 僅跑測試與 CPU 求解基準，LLM/VLM 與大量解析跑於本機或自架 GPU 節點。 |
| **LLM 抽取與護欄** | 直接產生結構化候選後核對 | **Schema Constrained Decoding + Span-Grounding Gate** | 強制每個抽取數值、日期與例外關鍵字必須在原文 `evidence_spans` 找得到精確字元偏移，否則拒收進 `NEEDS_REVIEW`。 |
| **繁中文件解析** | `lxml` + 泛稱 PDF/OCR | **HTML: `trafilatura`/`selectolax`；PDF: `PyMuPDF` + `Docling`；OCR: `PaddleOCR`** | 繁體中文條文、附表、跨頁但書對版面與閱讀順序極度敏感，`PaddleOCR` 與 `Docling` 值得以繁中標註集比較；VLM 僅作複雜掃描件最後防線。 |
| **儲存架構** | SQLite + DuckDB 同步運作 | **SQLite (WAL + FTS5) 為唯一寫入核心；DuckDB/Parquet 僅作唯讀分析層** | 避免 P0–P3 雙資料庫 Schema 維護成本；SQLite WAL 足夠支撐單寫入彙整與租約式任務佇列。 |
| **求解器群組** | CP-SAT + MILP + Z3 + (MCTS) | **MVP 僅保留 OR-Tools CP-SAT + Z3 + Python 模擬器** | 雙求解器可作離散資源規劃與部分非線性/邏輯驗證；MILP (HiGHS) 與 MCTS 列為實測出現瓶頸後才啟用之擴充項。 |
| **實體比對索引** | 向量相似度作候選 | **FTS5 + 確定性正規化 ID + `rapidfuzz` 字串匹配優先** | 法律與機構名稱/代號講求精確對齊，向量索引易誤配相似名詞，延後至跨領域階段視需要評估。 |

---

## 1. 目的與背景

公開資料持續增加且形式不一，單靠人工閱讀難以掌握跨文件關聯、版本異動、複雜限制及可行的狀態組合。本計畫研究自動資料蒐集、自然語言結構化、形式化規則表示、關聯分析、約束求解及獨立驗證，建立可重現、可追溯、可持續更新的通用研究環境。

**核心問題**：在未預先指定答案或完整行為序列的情況下，系統能否從既有與新增規則中，自動提出符合指定目標和限制的候選解，並以可核實證據及獨立模型驗證？

本版採**神經符號分離架構**：語言模型僅負責語意理解、候選結構化抽取、別名建議與證據補查引導；確定性程式負責型別、優先順序編譯、狀態轉換、精確數值計算、限制求解及獨立驗證。第一版不直接執行外部操作。

---

## 2. 基本原則

- 初期以台灣適用法律及合法取得的公開資料為研究範圍，遵守資料授權、存取規範（`robots.txt` / API TOS）及有效契約義務。
- 原文、推導、假設及外部事實嚴格分層保存；缺少證據不得視為已成立。
- 已知違反適用限制的結果必須排除（`REJECTED`）；無法確認的條件應保持 `UNKNOWN`，必要時由適當專業人員確認。形式化證明不能取代法律解釋。
- 優先免費、開源、可替換的工具，避免付費服務成為必要依賴；硬體、儲存與執行額度須先經探針實測（P0.5）。
- 公開儲存庫只保存通用技術規格、程式及合成或合法公開之測試資料，不提交憑證、個資、受授權限制原文或私人研究資料。
- 外部文件一律視為不可信輸入（Untrusted Data），禁止將其內容作為執行指令；禁止任意 `eval`、未受控工具呼叫與未授權網路存取。
- 不預先假定特定求解器永遠最快，也不宣稱有限資源下的搜尋具有全域完備性；一切優劣以基準實測為準。

---

## 3. 整體架構與資料流

```mermaid
flowchart TD
    subgraph Ingestion ["1. 離線蒐集與結構化管線 (Incremental Pipeline)"]
        A[雙佇列來源排程] --> B[蒐集與內容雜湊去重]
        B --> C[(SQLite 雙時間軸原文庫)]
        C -->|實質內容變動| D[分級解析: HTML/PDF/Docling/PaddleOCR]
        D --> E[LLM 結構化抽取 + Span-Grounding 校驗]
        E --> F[規則編譯器: Dual-Rail 三態 / 有理數 / 優先順序展開]
        F --> G[(雙分型資源-動作圖 & 禁止索引)]
    end

    subgraph Solving ["2. 自主目標生成與聯合求解管線 (Goal Gen + Joint Solving)"]
        GG["Goal Registry & Goal Generator: 主動衍生型別化目標"] --> Q_in[查詢輸入: 初始狀態 / 目標 / 門檻 / 模式]
        Q_in --> P_filter[保守過近似預篩 & 禁止/義務召回]
        G --> P_filter
        P_filter --> Router{確定性求解分流器}
        Router -->|可精確整數化線性/排程| CP[OR-Tools CP-SAT 時間展開聯合規劃]
        Router -->|非線性/實數/反例查詢| Z3S[Z3 聯合規劃與區間驗證]
        CP --> Sim[獨立 Python 模擬器逐步見證驗證]
        Z3S --> Sim
        Sim --> Z3Adv[Z3 區間魯棒性反例 & 衝突檢查]
        Z3Adv --> State[多軸結果狀態機: solver_status / evidence_status / freshness]
    end

    subgraph Feedback ["3. 增量失效與靶向補查迴圈"]
        B -->|舊規則變更或新增限制規則| Inv[依賴圖 + 主體/資源/時間特徵召回標記 STALE]
        Inv --> P_filter
        State -->|僅取經門檻過濾之最小 UNKNOWN 假設集| M[補查任務合併與優先排程]
        M --> A
    end
```

每個模組透過明確的 Pydantic / JSON Schema 資料契約交換資訊。不得以單次大型模型提示取代搜尋、編譯與驗證管線。

---

## 4. 資料探索、蒐集及版本

### 4.1 來源策略與熔斷控制

以雙佇列管理來源，**P0–P2 僅使用「已知來源」佇列，P3+ 才開放受控探索**：

| 佇列 | 功能 | 資源配額與熔斷 |
| --- | --- | --- |
| **已知來源** | 公開 API（政府開放資料 JSON/XML）、官方條文目錄、RSS、公告及具穩定版本的文件 | 依更新頻率排程，採用 `ETag`/`Last-Modified` 與指數退避重試 |
| **靶向／探索來源** | 初始 90% 服務於「缺失證據補查」；10% 用於引用擴展及非既有目標的來源探索，依實測調整 | 最高跳數 `depth <= 2`、每日 token/請求上限；若有效新規則產出率 `< 5%` 自動降額或暫停 |

新來源入庫前先檢查存取規範與授權標記；URL 正規化不得改變資源身份。精確內容雜湊可去重；SimHash/MinHash 只標記近似候選，保留所有可能有實質差異的版本，特別是數字、否定詞、日期及附註。

### 4.2 雙時間軸（Bitemporal Versioning）

所有文件與派生規則皆維護雙時間軸：
- `valid_from` / `valid_to`：外部世界規則或事實的生效／失效期間（含未生效預告與過渡條款）。
- `system_from` / `system_to`：系統擷取、修訂與取代該紀錄的時間。
- 伴隨欄位：`published_at`、`fetched_at`、`source_id`、`content_hash`、`license_tag`、`parser_version`、`citation_refs`。
- **防誤判規則**：來源抓取失敗或停更不得推定原規則仍然有效，必須更新新鮮度指標並將依賴結果標記待複核／降級。內容、解析器、schema 或模型版本變動時依需要重解析；資料新鮮度與新增規範亦可觸發依賴重算。

---

## 5. 文件解析及證據對齊

### 5.1 分級確定性優先管線

1. **HTML / JSON / XML / CSV**：優先確定性解析（`trafilatura`、`selectolax`、`lxml`），直接保留 DOM XPath 與欄位路徑。
2. **原生文字 PDF**：依授權與精確度實測選用 `pypdf`、`pdfplumber` 或 `PyMuPDF (fitz)`（採 AGPL/商業雙重授權，需符合授權義務）搭配 `Docling` 擷取頁面座標（`bbox`）、閱讀順序、巢狀條款結構及表格行列。
3. **掃描件與跨頁複雜表格**：使用 `PaddleOCR`（繁體中文及表格模型）取得文字與座標；僅於表格跨頁錯位或版面模糊時，才由本地 VLM 輔助校正。
4. **LLM 結構化抽取與強制校驗閘門（Span-Grounding Gate）**：
   - 使用 JSON Schema 受限解碼（Constrained Decoding）抽取主體、資源、數值、條件、例外（「但」、「除…外」、「準用」、「不適用」）與附註。
   - **確定性校驗閘門**：抽取出的數值、單位、生效日與例外條文片段，**必須在原文 `evidence_spans` 中匹配到精確字元偏移與子字串（或 OCR 座標）**；無法對齊、數字與單位矛盾或版面關聯不明確者，一律阻擋編譯並標記 `NEEDS_REVIEW`，嚴禁猜測補值。
   - 防護機制：對檔案大小、頁數、解壓縮比率與 URL 目標位址（防範 SSRF / Zip bomb）設硬上限，外部文字送入模型時與系統提示嚴格隔離。

---

## 6. 混合式規則中介語言（Rule IR）

### 6.1 四層架構與語意強化

| 層 | 用途 | v0.3 新增關鍵語意 |
| --- | --- | --- |
| **Deterministic IR** | 金額、數量、比率、上下限、時間窗、集合、狀態轉換 | 所有數值強制使用**精確有理數（`Fraction(p, q)`）或固定比例整數（`int64` + `scale`）**，明確定義捨入方向（如無條件捨去/進位）。 |
| **Semantic Preconditions** | 無法完全形式化的資格、開放概念、外部事實與裁量條件 | 綁定 `abductive_cost`（補查或人工確認成本權重），供求解器在假設模式下最小化依賴。 |
| **Policy & Defeasible Layer** | 禁止、義務、優先順序、例外與互斥 | 區分 **Hard Invariant**（不可覆寫之絕對禁止）與 **Defeasible Rule**（帶 `priority` 與 `overrides` 參考，參考 Catala 在編譯期展開為互斥防衛條件）。 |
| **Evidence** | 原文定位、適用時間與模型追蹤 | 必含 `doc_version_id`、`span_id`、`extractor_version`、`grounding_verified`。 |

### 6.2 合成資料示例（v0.5）

```json
{
  "schema_version": "0.5",
  "rule_id": "syn_transfer_001",
  "kind": "transition",
  "scope": "synthetic",
  "jurisdiction": "synthetic_tw",
  "subject_scope": ["entity_type_A"],
  "priority": 10,
  "overrides": [],
  "priority_evidence": {"source_ref": null, "status": "UNKNOWN"},
  "inputs": [
    {"resource": "token_A", "unit": "unit", "amount": {"ref": "x"}, "consume": true}
  ],
  "outputs": [
    {
      "resource": "token_B",
      "unit": "unit",
      "amount": {"op": "mul", "args": [{"ref": "x"}, {"rat": [2, 1]}]},
      "rounding_mode": "exact"
    }
  ],
  "constraints": [
    {"op": "le", "args": [{"ref": "x"}, {"int": 100}]}
  ],
  "triggered_events": ["ev_transfer"],
  "reversal_conditions": [],
  "external_dynamics": {
    "settlement_latency_steps": 1,
    "realization_ratio": {"rat": [1, 1]},
    "capacity_per_period": {"int": 100}
  },
  "semantic_preconditions": [
    {"id": "p1", "predicate": "eligible_subject", "status": "UNKNOWN", "abductive_cost": 1, "evidence_refs": []}
  ],
  "valid_time": {"from": null, "to": null},
  "system_time": {"from": "2026-12-15T00:00:00Z", "to": null},
  "evidence_refs": [],
  "status": "UNKNOWN"
}
```

> 上述合成範例僅用於測試編譯器、型別與求解器；缺少 `valid_time` 與 `evidence_refs` 者，在真實資料模式下一律不得進入 `Strict Mode` 求解。

### 6.3 編譯器與三態判定邏輯

1. **三態值**：`TRUE`（充分證據支持）、`FALSE`（證據否定）、`UNKNOWN`（缺漏、衝突或需專業判斷）。
2. **兩種求解模式**：
   - **Strict Mode（嚴格可驗證解）**：必要正向前提為 UNKNOWN 時不得啟用該動作；但可能適用的禁止、義務或例外為 UNKNOWN 時不得直接忽略，須阻擋已確認結果或證明所有相關未知情境均安全。
   - **Abductive Mode（條件假設探索）**：允許以布林變數 $a_p \in \{0, 1\}$ 暫時假設 `UNKNOWN` 前提 $p$ 成立，但目標函數以詞典序（Lexicographic）優先最小化 $\sum \text{abductive\_cost}(p) \cdot a_p$，藉此找出**所需補充證據最少**的候選解，不得提升為已確認結果。
3. **算術安全檢查**：編譯期檢查所有常數與變數界線，轉換給 CP-SAT 前自動乘以分母最小公倍數（LCM）並驗證不會超過 `int64` 溢位界線；發現非線性乘法（如決策變數相乘）或未知算子時，明確標記並分流給 Z3 或回報不支援，禁止無聲轉為浮點近似。

---

## 7. 實體、狀態與雙分型關聯圖

- **實體與資源識別**：結合發行者、名稱空間、法定／官方代碼、地區、計量單位與有效時間建立確定性主鍵；`SQLite FTS5` + `rapidfuzz` 產生別名對齊候選，**禁止僅依向量相似度自動合併實體**。
- **狀態向量（State）**：記錄各期可用資源餘額、在途鎖定資源（因 `settlement_latency` 尚未生效）、已觸發資格、未履行義務（`reversal_conditions`）與各層級剩餘額度。
- **雙分型動作－資源圖（Bipartite Action-Resource Graph / Typed Petri Net）**：
  - 取代不易落地的泛稱超圖：建立「**資源／條件節點**」與「**動作轉移節點**」兩種節點，透過角色邊（`INPUT`, `OUTPUT`, `PRECONDITION`, `PROHIBITION`）連結。
  - 在 `SQLite` 以關聯表持久化，並於記憶體以輕量圖引擎（`rustworkx` 或二分 NetworkX）執行 **Cone-of-Influence 反向可達性剪枝**與 **相關禁止條件獨立召回**。

---

## 8. 搜尋、求解器分流與外部限制

### 8.1 核心求解管線（取代原三層串行猜測）

```mermaid
flowchart LR
    GG[Goal Generator / 指定目標] --> Q[目標與初始狀態]
    Q --> P[1. 保守過近似預篩 & 禁止/義務召回]
    P -->|相關子圖 <= 起始閾值| R{2. 確定性分流器}
    P -->|子圖過大或超時| M["巨集分解 / Beam 候選子集 (search_scope=incomplete)"]
    M --> R
    R -->|可安全整數化線性/排程| CP[OR-Tools CP-SAT 時間展開聯合求解]
    R -->|非線性/實數/反例查詢| Z3[Z3 聯合求解]
    CP --> V1[3a. 獨立 Python 模擬器重算]
    Z3 --> V1
    V1 --> V2[3b. Z3 區間不確定性反例檢查]
```

1. **預篩階段（Cone-of-Influence & Policy Recall）**：從目標資源與狀態出發進行反向可達分析，找出所有可能貢獻目標的動作；同時獨立召回所有與路徑涉及資源、實體或期間重疊的 `PROHIBITION` 與全域不變量。
2. **聯合有界規劃（Joint Bounded Planning）**：將時間步 $t = 0 \dots T-1$（MVP 測試 $T \in [2, 6]$）展開為單一約束模型，同時決定「每步執行哪些動作」與「各動作投入多少數值」。
3. **確定性分流器（Automatic Router）**：
   - **OR-Tools CP-SAT（預設主力）**：適用所有可安全縮放為整數的線性資源流、離散互斥選擇、期間額度與排程延遲（`settlement_latency`）。
   - **Z3（邏輯與非線性備援／基準）**：當模型出現變數相乘／除、無界有理數或複雜布林量化條件時自動路由至 Z3（`QF_LIA` / `QF_NRA` 等適用片段，非線性整數或量化公式不保證可解）。
   - **MILP / MCTS（延後選項）**：僅在實測發現連續鬆弛瓶頸或大型多步探索超時時，才納入基準對照。
4. **獨立雙重驗證**：
   - **獨立 Python 模擬器**：不共享求解器任何編碼邏輯，直接讀取 Rule IR 與求解見證（Action Sequence + Variable Values），逐步重演狀態轉移、檢查負值、資源守恆、額度與延遲。
   - **Z3 反例驗證**：針對包含 `uncertainty_bounds` 的候選見證，查詢是否存在不確定參數組合導致違反禁止或約束；並於測試期執行「CP-SAT vs Z3」小規模差分一致性驗證。

### 8.2 外部世界動態限制欄位

每項動作或資源依適用性建模下列欄位，區分「確定常數」、「已知區間」與「未知 (`UNKNOWN`)」：

| 欄位 | 數學與狀態意義 |
| --- | --- |
| `realization_ratio` | 名目輸出轉換為實際可用資源之比例（有理數或區間） |
| `capacity_per_period` | 單一期間內跨主體或全域之最大處理容量 |
| `settlement_latency` | 動作觸發後，輸出資源進入 `pending` 佇列並於 `t + latency` 才轉為可用之步數 |
| `quota_scope` / `quota_certainty` | 額度歸屬範圍（個人／群組／全域／期間）與是否已獲證據確認 |
| `reversal_conditions` | 觸發撤回、取消或返還義務之條件，轉為狀態中的強制負債項 |
| `fixed_cost` / `variable_cost` | 動作啟用之固定成本（由布林變數觸發）與比例變動成本 |
| `uncertainty_bounds` | 外部參數已知區間 `[low, high]`，供分開計算 **Nominal** 與 **Worst-Case (Robust)** 可行性 |

---

## 9. 多軸結果狀態機與靶向補查迴圈

結果紀錄必須將數學求解、搜尋範圍、證據、法務審查與新鮮度拆分為獨立欄位保存（見第 15.5 節），不得合併為單一總分；**頂層摘要狀態僅為便於派單與顯示之推導標籤，絕不覆蓋底層軸線事實**：

- **獨立保存軸線**：`solver_status`（`SAT` / `UNSAT` / `TIMEOUT` / `UNSUPPORTED` / `MODEL_INVALID`）、`search_scope`（`bounded_complete` / `incomplete_subset`）、`optimality`（`OPTIMAL` / `FEASIBLE` / `NONE`）、`best_bound`、`evidence_status`、`legal_review_status`、`freshness`（`FRESH` / `STALE`）。

| 推導摘要狀態 | 判定條件與後續動作 |
| --- | --- |
| `REJECTED` | 違反硬禁止或於完整界內證明 `UNSAT`（`search_scope=bounded_complete`），保存反例或 UNSAT 原因；**逾時、模型不支援、`MODEL_INVALID` 或不完備搜尋均不得標記為此狀態** |
| `UNKNOWN` | 包含三類子因：(a) **缺漏正向條件**（僅 Abductive 存在解）；(b) **存在未確認之禁止／義務／例外**阻擋確認結果；(c) **模型不支援／求解逾時／`incomplete_subset` 無解**。僅 (a)(b) 具備明確缺漏謂詞時派發補查任務 |
| `MODEL_FEASIBLE` | Strict Mode 下求解成功且通過獨立模擬器與區間反例檢查，無未確認之阻擋禁止／義務，尚待外部即時事實或專業核對 |
| `EVIDENCE_VERIFIED` | `MODEL_FEASIBLE` 且所有引用條文、額度、優先關係與外部條件皆具最新有效證據（`freshness=FRESH`） |
| `REVIEWED` | 於明確時間區間與條件範圍內完成必要領域／專業審查 |
| `STALE` | 獨立標記於 `freshness` 軸（上游雙時間軸變更、新增限制規則、抓取逾時過期或依賴失效），觸發增量重算但不抹除原求解紀錄 |

**靶向補查流程**：`Abductive K-Best 假設集合（已固定改善門檻與硬限制）` + `阻擋中之未確認禁止/義務` → 合併相同缺漏謂詞（Deduplicate）→ 寫入高優先來源／補查佇列 → 取得並通過 Span-Grounding → 更新 IR 與三態 → 依依賴圖及特徵召回重算既有與新增規則可能影響的 `search_jobs`。

---

## 10. 技術選型與運算部署（暫定）

### 10.1 計算面與 CI 面分離架構

- **GitHub Actions（CI / 驗證面）**：僅執行 `ruff`/`mypy`、Rule IR 編譯器單元測試、合成世界盲測（CP-SAT + Z3 + Python 模擬器均可在 CPU 執行，實際耗時待測），**不運行 LLM/VLM 推論與大規模爬蟲**。
- **本機／自架運算節點（Execution Plane）**：執行排程蒐集、`PaddleOCR`/`Docling`、本地開源模型推論與私有 SQLite 寫入；透過 OpenAI-compatible Adapter 抽象模型呼叫（支援 `Ollama` / `vLLM` / `llama.cpp` 或受控 API），強制記錄 `(model_id, digest, prompt_version, seed)`。

### 10.2 核心工具清單

| 模組 | 暫定選型（v0.3–v0.5） | 備註與授權原則 |
| --- | --- | --- |
| **蒐集與去重** | `httpx`、`trafilatura`、`selectolax`、`Playwright`（fallback）、SimHash | 遵守速率限制與來源規範 |
| **解析與對齊** | `lxml`、`pypdf` / `pdfplumber`（或 `PyMuPDF`）、`Docling`、`PaddleOCR` | `PyMuPDF` 採 AGPL/商業授權需另行確認；VLM 僅於表格／掃描異常時啟用 |
| **語言模型介面** | `Pydantic` + OpenAI-compatible Adapter | 強制 JSON Schema 與 Span 對齊驗證 |
| **持久化與索引** | `SQLite`（WAL + FTS5 + 壓縮快照）、`rapidfuzz` | `DuckDB` / `Parquet` 僅作唯讀基準分析 |
| **圖與預篩** | `rustworkx`（或 `NetworkX` 二分圖投影） | 執行 Cone-of-Influence 剪枝 |
| **求解與驗證** | `OR-Tools CP-SAT`、`z3-solver`、獨立 Python 模擬器 | MILP 與 Lean 4 依 P4+ 實測條件再評估 |
| **任務與測試** | Python CLI + SQLite 租約佇列、`pytest`、`hypothesis` | 以屬性測試驗證編譯器不變量 |

---

## 11. 資料表與執行工作流

### 11.1 SQLite 核心資料表（Single-Writer 彙整）

平行解析與抓取 worker 產出不可變 JSONL/Parquet 分片，由單一寫入進程透過冪等鍵寫入 SQLite：

1. **來源與版本層**：`sources`、`discovery_queue`、`documents`、`document_versions`（雙時間軸）、`evidence_spans`（頁碼、bbox、字元偏移、hash）。
2. **語意與規則層**：`entities`、`entity_aliases`、`resources`、`rules`、`rule_versions`、`semantic_preconditions`、`rule_dependencies`（用於增量失效）。
3. **求解與稽核層**：`task_leases`（冪等鍵、租約逾時、重試次數）、`search_jobs`、`solver_runs`、`results`、`review_records`、`benchmark_cases`。

### 11.2 執行管線（單一 CLI 驅動，依事件與排程觸發）

| 階段 | 命令／工作流 | 觸發條件 |
| --- | --- | --- |
| `01 Discover` | 來源更新與靶向補查排程 | 每日定時或 `UNKNOWN` 最小假設產生 |
| `02 Collect` | 抓取、去重與雙時間軸寫入 | 依來源排程頻率 |
| `03 Parse` | 分級解析、抽取與 Span 校驗 | `content_hash` 實質變動 |
| `04 Compile` | 型別、有理數、優先順序展開與依賴標記 | IR 或版本變動 |
| `05 Solve & Verify` | 預篩 → 聯合求解 → 模擬器與 Z3 驗證 | 查詢提交或上游標記 `STALE` |
| `06 Report` | 產出可重現稽核報告與補查清單 | 結果狀態變更 |
| `07 Benchmark` | 合成盲測、Oracle 對照與解析黃金集評估 | 每週或編譯器／求解器版本變更 |

---

## 12. MVP 執行計畫與量化 Go/No-Go 關卡

嚴禁跳過合成盲測直接爬取全網。以下為具體階段與必須通過之關卡：

| 階段 | 核心交付內容 | Go / No-Go 量化驗證標準 |
| --- | --- | --- |
| **P0 (純引擎基礎)** | Rule IR Schema、有理數／算術溢位檢查、Dual-Rail 三態與優先順序編譯器、SQLite 核心表（不綁定 OCR／LLM） | 通過 **E1**（型別與狀態與手算一致）與 `hypothesis` 屬性測試 0 失敗；純 CPU 可於秒級運行 |
| **P1 (純引擎盲測與目標生成閉環)** | **合成世界生成器**（預植多步隱藏正解、延遲、額度、假動作、矛盾與 `UNKNOWN`）+ **Exhaustive BFS Oracle** + **聯合 CP-SAT/Z3 + 獨立模擬器 + Goal Generator** | 通過 **E2–E8**（有限窮舉保留集可行性／最優值／等價見證一致、雙求解器差分一致、無預篩漏解、未確認禁止不誤放行、增量一致）；不依賴 LLM 或爬蟲 |
| **P2 (單一高結構化來源 + 解析前置)** | 接入 1 個台灣高結構化公開資料來源（開放資料 JSON/XML 或結構化條文），打通雙時間軸、異動偵測與增量 `STALE` 重算；視需要啟動繁中解析探針前置評估 | 舊規則異動與**新增限制規則**皆能準確標記受影響結果（與全量重算一致），未變動規則零重複解析 |
| **P3 (版面解析與補查)** | 導入繁中文件解析探針（20 份樣本實測吞吐／授權／Span 對齊率）、`pypdf`/`pdfplumber`/`Docling`/`PaddleOCR` + Span-Grounding Gate + Abductive K-Best 最小假設補查閉環 + 黃金例外測試集（50–100 份實例） | **關鍵例外／但書召回率 $\ge 95\%$**（研究里程碑）；未對齊抽取 100% 攔截為 `NEEDS_REVIEW`；正式結果仍須核實所有已知限制 |
| **P4 (第二異質領域)** | 接入第二個異質公開領域，驗證跨來源狀態轉移組合、Goal Generator 跨命名空間發現與共用資源求解 | **Rule IR 核心無需針對領域改寫**，可產出跨領域多步驟見證 |
| **P5 (受控探索與營運)** | 啟用受控 10% 自主探索與產出率熔斷、完整基準儀表板與稽核封裝 | 探索無效雜訊受配額控制，全流程可指定版本重跑並完整重現 |

---

## 13. 原待審查問題之架構決策總結（v0.3 基礎；以 v0.4–v0.5 修正為準）

1. **是否導入 Catala、Rego、Datalog、ASP 或 PDDL？**
   - **決策**：不直接引入其完整運行時，改以 **Pydantic Typed AST** 吸收關鍵語意——編譯期借鑑 **Catala** 優先順序展開處理例外，索引借鑑 **Datalog** 分層召回禁止規則，求解期以時間展開 **CP-SAT / Z3** 取代 PDDL，避免多套語言與數值層不一致。
2. **Beam Search、MCTS、有界規劃與完整搜尋如何取捨？**
   - **決策**：在 $T \le 6$ 且剪枝後動作數 $\le 300$ 時，**優先採用聯合有界 CP-SAT/Z3（僅在完整建模、保守預篩、有限界限及求解完成時才可聲稱界內完備）**；僅當實測單次求解超過 30 秒或動作空間爆炸時，才引入求解器鬆弛引導的 Beam Search 作為外層動作集縮小器。
3. **CP-SAT、MILP、Z3 如何分流與聯合求解？**
   - **決策**：必須**聯合求解**動作選擇與數值分配。編譯器依 IR AST 特徵自動分流：整數／比例線性／排程進 **CP-SAT**；非線性乘除、實數區間或全稱反例驗證進 **Z3**；MILP (HiGHS) 延後至出現大尺度純連續流瓶頸時再評估。
4. **如何建立版面感知的高品質黃金資料集？**
   - **決策**：採雙軌制——(1) **合成變異集**（將乾淨條文自動切頁、插入頁首噪音與 OCR 混淆字元測試韌性）；(2) **實務標註集**（50–100 份涵蓋 HTML、原生 PDF、掃描附表之台灣公開文件，將「但書、附註、排除清單」獨立拆項計算召回率）。
5. **如何表達共享額度、時間延遲、撤回條件與外部不確定性？**
   - **決策**：分別建模為「共用的 `(scope_id, period)` 狀態計數器」、「資源延遲生效佇列 (`avail_at = t + latency`)」、「強制清償負債狀態（目標達成前須歸零或有界）」與「獨立的 Nominal vs Worst-Case 區間魯棒驗證」。
6. **如何維持探索能力同時控制雜訊與模型成本？**
   - **決策**：P0–P2 關閉自由探索；P3 起 90% 預算給「Abductive 最小假設」靶向補查，10% 探索設跳數上限與有效規則產出率熔斷器（`< 5%` 即暫停），並於 LLM 呼叫前完成 URL 正規化與 SimHash 去重。
7. **如何盲測跨來源、多輸入多輸出與未預先指定的行為序列？**
   - **決策**：於 P1 建置「合成 Petri Net 世界產生器」，隨機生成含跨領域轉換與陷阱的規則庫，隱藏正解序列後分別以窮舉 BFS Oracle（小圖）與聯合求解器比對召回率與反例率。
8. **如何評估本機開源模型、免費執行環境與儲存可持續性？**
   - **決策**：明確切割 GitHub Actions（僅跑無 GPU 的 CI 與合成 solver 測試）與本機/自架節點（推論與爬蟲）；並在 P0.5 先行對 20 份樣本執行吞吐量、記憶體與 Span 對齊探針，再決定量化模型規格與批次並行度。
9. **何時需要引入 Lean 4？**
   - **決策**：僅當同時滿足「Rule IR 穩定（P4 後）」、「雙求解器差分測試出現難以靠 `hypothesis` 涵蓋的編譯邏輯邊界錯誤」及「需要對編譯/驗證核心輸出外部可核查之形式證明」三條件時，才針對編譯器核心（Kernel）評估導入 Lean 4。

---

## 14. 技術參考

- Z3 Theorem Prover: https://github.com/Z3Prover/z3
- Google OR-Tools (CP-SAT): https://developers.google.com/optimization
- Catala (Prioritized Default Logic): https://catala-lang.org/
- Docling (Layout-aware Document Parsing): https://github.com/DS4SD/docling
- PaddleOCR: https://github.com/PaddlePaddle/PaddleOCR
- JSON Schema: https://json-schema.org/
- Lean 4: https://lean-lang.org/

---

## 15. v0.4 第二輪獨立審查與必要修正

本節為本輪架構決策，與前輪不一致時以本節為準。前輪建議保留在本文供比較，不把任何設計推論視為已完成實測。

### 15.1 採納與修正紀錄

| 前輪建議 | 本輪決策 |
| --- | --- |
| 可達性預篩後聯合求解動作和數值 | 採納，作主要搜尋方式；保留完整小模型 oracle |
| CP-SAT 主力、Z3 分流與獨立模擬 | 採納，但以支援的算術片段、溢位與狀態判定，不以模型名稱保證完成 |
| Abductive 最小假設 | 採納作證據補查；修正目標順序、未知禁止與結果分類 |
| 優先規則與硬性不變量 | 採納；補三態否定、適用性、優先關係證據及衝突判定 |
| 雙分型資源－動作圖 | 採納作索引；以 IR 狀態轉換為真正語意，不等同完整 Petri Net 執行器 |
| 受限解碼與 Span-Grounding | 採納；證據定位不是語意正確或完整性的證明 |
| 本機推論與 CI 分離 | 部分採納；不要求自架 GPU，CPU 可用，公開來源的輕量定時工作可評估在 CI 額度及政策內運行 |
| SQLite 單寫入 | 採納；WAL 僅適用同主機持久化，不跨 runner 共享 |
| 固定 300 動作、30 秒、95% 召回門檻 | 僅作起始實驗參數，不能當作普遍效能或真實資料正確性保證 |

### 15.2 自主目標生成：補足原始研究問題

前輪只處理已指定目標的規劃，未完整處理人類不知應查詢何種目標的情況。新增 Goal Registry 與 Goal Generator，輸入為初始狀態、資源類型、可觀測指標與新增規則，輸出為型別化研究目標。

目標 DSL 包含 metric、direction、baseline、horizon、budget、scope、minimum_improvement、hard_constraints。初期支援資源使用效率、成本、時間、容量、合法可達狀態與基準差異等通用目標族；由型別、單位及可觀測性篩選。不同單位不得直接加總，目標權重不能改寫硬性限制。LLM 只能提出目標及缺漏證據需求，不能新增事實或權限。

每批異動可自動建立對應目標，分配已知目標重算與陌生目標探索預算，保存未探索範圍及重複結果。此能力應使用合成資料獨立盲測，不以提示中預先提供答案代替探索。

### 15.3 完整的聯合有界模型

每個模型必須明定初始狀態、動作選擇、參數、前置條件、輸入消耗、輸出、事件觸發、狀態延續（frame constraints）、共享額度、等待及到期、終局目標。禁止資源憑空增加、重複使用或重複計入；規則有證據支持的外部輸入則須另行記帳。

第一版採離散時間、單步一個主要動作及可選等待，並允許同一真實事件觸發多項規則；同步動作或更精細時序待測後擴充。明示所有步數、時間粒度、參數上下界及並行假設。狀態包含歷史依賴條件，不能只按餘額合併；終局不得忽略在途資源、債務或後續必要義務。

可達性預篩採保守 over-approximation：除了資源輸出，也追蹤條件、事件、義務解除及副作用依賴。無法證明排除安全時保留動作；圖路徑不能證明時間及資源可行。以「無預篩」模型測試預篩漏解。大模型若採 Beam 或子集縮小，結果須標記搜尋範圍不完備，不能以子集 UNSAT 推論全域無解。實作 lazy grounding 與狀態去重作為後續可測優化。

### 15.4 未知、例外與 Abductive 語意

以帶證據的 TRUE/FALSE/UNKNOWN 實現明確的三態運算，UNKNOWN 的否定仍是 UNKNOWN。規則優先關係需有權威來源和適用範圍證據；一般規則與特別規則、引用與替代不能只按數字 priority 或日期決定。優先圖必須檢查循環、同級衝突和未確認例外，不能用假定優先關係硬解。只有已確認不可覆寫的規範才編譯為絕對不變量。可能適用但尚未確認的禁止、義務或例外阻擋已確認結果，不因停用 UNKNOWN 正向動作而消失。

Abductive Mode 先固定有意義的目標改善門檻與所有硬限制，再最小化待查證前提的成本，最後最佳化目標。否則空序列或零改善解會因假設成本最小而勝出。最小假設成本不是法律風險分數；不得把已知 FALSE、禁止、身份或真實性要求任意反轉。假設不得作為已證實事實。可枚舉具差異的前 K 組最小成本或近最優假設集合，避免只補查單一解；只在最小性已獲證明時稱為最小，否則標為已找到的假設集合與成本上界。

加權最小假設求解先用既有 CP-SAT/Z3 目標函數，不預設必須實作 hitting set；若日後使用 unsat-core/hitting-set 演算法，再依基準比較。需對假設、證據及實際外部事實分別保存版本。

### 15.5 求解、數值安全與驗證狀態

CP-SAT 僅接收可精確整數化的支援模型；逐項檢查係數、變數域、線性式累計界線、LCM 及目標函數溢位，不能只檢查單一常數。能安全表達的乘法等整數約束可用原生算子，否則分流或回報不支援。Z3 對非線性整數、混合及量化模型不保證完成；不能將 QF_NRA（無量詞非線性實數）當作所有非線性模型的通用理論。以官方 CP-SAT 與 Z3 文件為準。

分別保存 solver_status、search_scope、optimality、best_bound、evidence_status、legal_review_status、freshness。FEASIBLE 不等於 OPTIMAL；MODEL_INVALID 是建模錯誤；UNKNOWN、逾時、搜尋截斷不得標 REJECTED。UNSAT 僅說明指定公式及範圍無解，不能保證真實世界沒有其他可行解。

先檢查模型非矛盾及見證可重演，避免空模型造成虛假的安全證明。不確定參數 U 須非空、具證據且包含已知相關性。固定見證 w 的反例查詢檢驗是否存在 u 使條件失效；SAT 回傳反例，UNSAT 僅表示在指定 U 和固定 w 下無反例，UNKNOWN 不可稱穩健。需要根據事件調整未來行為時，屬不同的策略規劃問題，第一版不承諾支援。

### 15.6 資料完整性及增量失效

建立來源 manifest，保存正文、附註、附件、引用、有效期、擷取與解析覆蓋狀態。受限解碼只保證語法結構，Span-Grounding 只證明來源定位；數值正規化、單位轉換及跨段推導需另有可重現的映射，不能要求衍生數值必定逐字出現。禁止、例外、義務、數值及有效日期需獨立核對語意和適用性。全文被解析不表示所有條件被完整抽取。

新規則不是舊規則異動的特例：既有結果可能從未引用新規則。由主體、動作、法域、資源、時間和事件特徵召回可能受到影響的既有結果；新增限制亦須觸發失效。無法安全縮小範圍時保守降級。版本快照與結果發布需具一致性，防止重算期間仍顯示過時結果。用新增禁止、撤回、未生效和追溯更正案例比較增量與全量重算。

### 15.7 計算與部署調整

P0–P1 在 CPU 可完整運作，不需網路、語言模型或 GPU。P2 允許輕量公開來源定時更新；根據實際資料量與平台政策評估 GitHub Actions 或本機排程。P3 再執行繁中文件解析探針，以 CPU 小型模型及確定性解析優先、複雜文件才升級 VLM；GPU 為選項而非前置條件。若沒有可持續運算節點，明示無法保證無人值守更新，不虛報免費且無限執行。

SQLite WAL 需位於同主機適合的檔案系統；不同 worker 或 runner 不共享活躍資料庫。以不可變分片、冪等匯入、原子快照及單寫入者管理，測試中斷及復原。暫定 Python 版本、套件鎖檔、模型 digest、硬體、執行參數與資料快照全部納入重現清單。

PyMuPDF 採 AGPL／商業雙重授權，不可直接假定所有使用方式都符合免費閉源部署。若不接受 AGPL 相應義務，優先測試適合需求及授權的 pypdf、pdfplumber 等替代工具；Docling、PaddleOCR 及模型權重亦逐一檢查。所有解析精確度、吞吐量與授權相容性以實測及實際使用方式判定。

### 15.8 P0–P1 最小實驗與驗證指標

優先建立最小可運行閉環，暫不實作 MCTS、MILP、Lean、VLM、全網探索、分散式 runner 或完整例外語言。P0 的 OCR 探針移至 P2/P3，不阻塞純引擎測試。先用標準函式庫、pytest、Hypothesis、CP-SAT、Z3；SQLite 與網路來源依階段導入。

| 實驗 | 測試內容 | 判定 |
| --- | --- | --- |
| E1 型別與狀態 | 精確整數、有理數、消耗、事件、延遲、義務 | 獨立模擬與手算一致 |
| E2 盲測 | 有限整數域合成世界；隱藏動作序列及答案 | 與獨立窮舉 oracle 的可行性、最優值及等價見證一致 |
| E3 求解器差分 | 同一 IR 分別編譯 CP-SAT、Z3 | 可比較片段的結果一致，逾時另計 |
| E4 安全預篩 | 有／無預篩與不同時間步 | 在有完整 oracle 的案例中不因預篩漏解 |
| E5 UNKNOWN／例外 | 未確認禁止、優先衝突、條件式解及空序列 | 不產生錯誤的已確認結果 |
| E6 增量 | 新增限制、版本更正及失效 | 與全量重算一致 |
| E7 自主目標 | 隱藏目標組合、跨兩個命名空間 | 分開計算目標發現及路徑求解的召回 |
| E8 效能 | 20/100/500 動作、2/4/6 步，按資源上限擴張 | 量測 p50/p95 耗時、記憶體、狀態數、超時及覆蓋 |

E2 的 100% 僅適用有限且真正窮舉的標註案例，不要求列舉所有等價最優序列。生成器、oracle 與求解器不得共用同一套有缺陷的轉換邏輯；測試含手工反例與獨立保留集。大型或連續域模型沒有完整 oracle 時，分開報告見證驗證及最佳化界線，不能捏造全域召回率。所有數量及門檻為初始研究設計，並非已達成數據。

真實文件以當時已知版本做時間序列回放，防止使用後來取得的資訊。研究階段採 95% 例外召回作改善里程碑，正式結果仍必須核實全部已知適用限制並保留不確定性，不能以統計指標取代合規審查。

### 15.9 本輪結論

採納前輪最重要的「聯合有界規劃」及「先純引擎盲測」方向；新增自主目標生成、保守預篩、未知禁止處理、新規則失效、精確狀態語意及實測部署。下一步應驗證 P0–P1 最小引擎，不再僅增加工具清單。其可行性取決於獨立實驗、可用算力、資料品質及有效限制的正確建模；目前尚未執行測試或部署。

補充官方技術參考：
- CP-SAT 整數建模與求解狀態：https://developers.google.com/optimization/cp/cp_solver
- Z3 算術理論及限制：https://microsoft.github.io/z3guide/docs/theories/Arithmetic/
- Z3 最佳化限制：https://microsoft.github.io/z3guide/docs/optimization/arithmeticaloptimization/
- PyMuPDF 授權：https://pymupdf.readthedocs.io/en/latest/

---

## 16. v0.5 第三輪技術審查與 P0–P1 實作收斂

本節整理針對 v0.4 修訂版的交叉審查意見，已完成與前文（第 3、5、6、8、9、10、12 節）之一致性對齊，並補強直接影響 P0–P1 編碼正確性的形式語意細節。

### 16.1 對 v0.4 修正之評價（全數採納的關鍵抓漏）

| v0.4 提出之修正 | 審查評價與影響 |
| --- | --- |
| **Strict Mode 下區分 `UNKNOWN` 正向條件與禁止／例外** | **極高價值抓漏**。v0.3「停用所有 `UNKNOWN` 規則」若誤套用於禁止或例外條文，會導致缺證據時反而變相放行；區分「正向動作須 `TRUE`、禁止／例外須證偽為 `FALSE` 否則阻擋確認結果」為正確安全性設計。 |
| **Abductive 目標排序修正（先固定改善門檻再最小化假設）** | **極高價值抓漏**。修補了原詞典序先最小化 $\sum w_p a_p$ 會收斂到「空序列／零動作（成本 0）」的退化解問題。 |
| **新增 Goal Registry 與 Goal Generator（§15.2）** | **核心問題補齊**。使系統真正回應第 1 節「未預先指定目標或行為序列」之發現能力，且嚴禁不同單位加總與權重覆寫硬限制。 |
| **新增規則之特徵召回失效（§15.6）** | **重要架構補洞**。單純依舊規則依賴圖無法發現「新增禁止／新上限」對既定結果的衝擊，改以主體、動作、法域、資源、時間與事件特徵召回方屬完備。 |
| **Kleene 三態否定與優先關係證據要求（§15.4）** | **正確**。禁止以經典否定翻轉 `UNKNOWN` 例外，並要求優先關係具來源與適用證據。 |
| **P0–P1 純 CPU 化與 `PyMuPDF` AGPL 授權提醒（§15.7–15.8）** | **務實**。將 OCR 探針移至 P2/P3 使 P0–P1 可零外部依賴驗證，並及早揭露 `PyMuPDF` 授權風險。 |

### 16.2 本輪發現之殘留矛盾與必補實作語意

1. **消除前後章節「雙重標準（Split-Brain）」**：
   - v0.4 僅於第 15 節覆寫部分規則，導致第 3、6.2、9、10.2、12 節仍殘留舊版 P0.5 OCR 關卡、單軸狀態機與舊版 IR 範例。v0.5 已將前述章節同步對齊第 15 節決策，使規格成為單一實作契約。
2. **二元求解器中之三態精確編碼：Dual-Rail `(is_true, is_false)` 規範**：
   - CP-SAT 原生僅支援二元布林變數。為嚴格實作「`NOT(UNKNOWN) = UNKNOWN`」與未知禁止阻擋，所有謂詞與公式 $p$ 在編譯期統一展開為互斥雙軌變數 $(p_T, p_F) \in \{0,1\}^2$ 且強制 $p_T + p_F \le 1$：
     - `TRUE` $\leftrightarrow (1, 0)$、`FALSE` $\leftrightarrow (0, 1)$、`UNKNOWN` $\leftrightarrow (0, 0)$。
     - **三態運算子**：$\neg p := (p_F, p_T)$；$(a \land b)_T := a_T \land b_T,\ (a \land b)_F := a_F \lor b_F$；$(a \lor b)_T := a_T \lor b_T,\ (a \lor b)_F := a_F \land b_F$。
     - **Strict Mode 安全閘門**：正向動作啟用須 `precond_T == 1` 且所有高優先覆寫 `override_F == 1`；對可能適用之禁止或義務 $q$，必須同時檢查「硬禁止不被觸發（`violated_T == 0`）」且將「`app_unknown`（既非明確適用亦非明確不適用）或 `violated_unknown`」列為阻擋條件——若計畫僅因未確認禁止／例外而被阻擋，結果須判為 **`UNKNOWN`（待補查阻擋禁止）**，不得誤判 `REJECTED` 或放行 `MODEL_FEASIBLE`。
3. **同一步驟（Intra-Step）觸發順序與終局邊界（Horizon Boundary）**：
   - v0.4 採用「單步一個主要動作，但同一事件可觸發多項規則」。若未定義步內順序，規則 A 消耗資源與規則 B 檢查餘額將產生隱含競態。**v0.5 規定**：每步 $t$ 採「**前置狀態唯讀求值 → 步內依賴 DAG 檢查 → 原子提交至 $S_{t+1}$**」；禁止同一單位資源在同一時間步內被多個觸發效果重複消費。
   - 針對 `settlement_latency` 與 `reversal_conditions` 的 $T$ 邊界效應：於終局 $t = T$ **必須明確結算未清償負債與在途資源**；未於 $T$ 內清償之義務或返還責任，禁止計入任何淨改善目標，且不得作為 `MODEL_FEASIBLE` 完成態，除非目標 DSL 明確宣告允許跨期未結負債之上限。
4. **自主目標生成器（Goal Generator）防退化與去重護欄（補強 §15.2 / E7）**：
   - 面對未指定目標的世界，若對所有資源／步驟排列組合生成目標，將造成目標爆炸與大量無意義循環（如無擔保借貸或中間代幣膨脹）。P1 實作 `Goal Generator` 須內建三項硬過濾：
     - **Observable Allowlist**：僅針對標記為終端價值、成本、合規指標或受異動規則直接影響的指標衍生目標，不對純中間暫存資源無條件最大化。
     - **淨值守恆／反套利基線**：最大化或效率型目標必須綁定固定初始稟賦與終局負債清償條件，防止「借新還舊／未結算在途資產」形成假性改善。
     - **支配與見證去重（Dominance & Witness Dedup）**：若多個衍生目標共用相同關鍵動作序列或被更嚴格目標支配，於 `Goal Registry` 折疊分群，避免重複派發求解與補查預算。
5. **Z3 最佳化穩定性與 E2／E3 等價判定準則**：
   - `z3.Optimize()` 在混合非線性或詞典序目標上可能較單純可行性查詢更易逾時或回傳 `unknown`。**實作準則**：`E3` 差分測試與區間反例驗證以 `z3.Solver()`（含增量 `push/pop` 或對離散目標做有界二分搜尋）作為基準對照；僅於純線性/整數安全片段使用 `Optimize()`。
   - **E2 / E3 等價定義**：當存在多重最佳解時，不要求 CP-SAT、Z3 與 BFS Oracle 輸出完全相同的動作排列；判定一致之條件為「`(可行性類別, 最優目標值或界線)` 一致，且**各自輸出之見證皆通過獨立 Python 模擬器驗證**」。
6. **Abductive K-Best 多樣性枚舉方法**：
   - §15.4 提出枚舉前 K 組最小或近最優假設集合。CP-SAT／Z3 實作時應透過對已求得假設向量 $S_i = \{p \mid a_p = 1\}$ 加入標準 **No-Good Cut（阻斷子句）** $\sum_{p \in S_i} (1 - a_p) + \sum_{p \notin S_i} a_p \ge 1$（或要求嚴格不同核心假設子集 $\sum_{p \in S_i} a_p \le |S_i| - 1$，優先探索非超集替代路徑），避免因相同假設集重複換動作順序而耗盡 $K$ 次預算。

### 16.3 收斂決策：凍結規格、啟動 P0–P1 實作

經過三輪架構與形式語意交叉審查（v0.2 構想 → v0.3 邏輯/工具重構 → v0.4 安全性與實驗補全 → v0.5 一致性與編碼細節對齊），核心高風險邏輯邊界均已明確化，**繼續純文件推敲的邊際效益已遞減**。

**建議立即執行動作**：
1. **凍結 P0–P1 技術規格（v0.5）**，不再於本輪新增解析器、探索策略或分散式工具清單。
2. **啟動 P0 實作**：建立 `Rule IR (Pydantic)`、有理數與 `int64` 溢位檢查、Catala 式優先展開與 **Dual-Rail 三態編譯器**，並完成 **E1** 與 `hypothesis` 屬性測試。
3. **接續 P1 閉環**：實作 `合成世界生成器`、`Exhaustive BFS Oracle`、`CP-SAT / Z3 聯合求解與分流`、`獨立 Python 模擬器` 與 `Goal Generator`，取得 **E2–E8** 第一批真實數據後，再依實測結果修訂 P2+ 設計。


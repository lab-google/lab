# LAB 專案 PRD v1.0

日期：2026-12-15  
狀態：實作規劃，非完成報告。  
既有規格：[REQUIREMENTS.md](REQUIREMENTS.md)、[LAB.md](LAB.md)。核心需求及儲存保密要求沿用。

## 1. 專案目標

每日自動蒐集公開資料、理解制度與交易規則、建立跨領域關聯，使用 Z3 自主搜尋合法正向現金流。使用者只需指定目標及限制，例如單一自然人、起始資金 NT$10,000、可重複執行，不需事先指定產業或操作組合。

優先研究同一人可合法反覆完成的正向新臺幣現金週期，其次為定期重置額度、有限次數、一次性獎勵、成本節省及其他商業機會。未知成本、資格、法律或契約限制不得視為零或已成立。初版只研究，不自動交易、申請或付款。

## 2. 資料來源與實際爬取網址

下列包含現有程式端點與擬新增來源入口。首頁、API 文件、資料集頁與直接資料端點用途不同；未完成 adapter 的來源須驗證授權、實際下載路徑、格式與解析結果，不將網站存在視為抓取成功。

### 2.1 法律、行政規則及政府制度

| 來源 | 實際網址 | 蒐集內容 |
| --- | --- | --- |
| 全國法規資料庫 | https://law.moj.gov.tw/ | 法律、命令、條文、沿革 |
| 法律 XML 資料集 | https://data.gov.tw/dataset/18289 | 批次法律資料 |
| 命令 XML 資料集 | https://data.gov.tw/dataset/18290 | 批次命令資料 |
| 政府開放資料完整清單 | https://data.gov.tw/datasets/export/csv | 自動發現政府資料來源 |
| 行政院公報 | https://gazette.nat.gov.tw/ | 新法規、修法、行政公告 |
| 財政部 | https://www.mof.gov.tw/ | 稅務、獎勵、行政解釋 |
| 金管會 | https://www.fsc.gov.tw/ | 金融制度及監管規則 |
| 司法院裁判書 | https://judgment.judicial.gov.tw/FJUD/default.aspx | 法律解釋、相關裁判 |
| 政府電子採購網 | https://web.pcc.gov.tw/ | 招標、決標、採購條件 |
| OpenFun 採購 API | https://pcc-api.openfun.app/api/listbydate?date=20261214 | 指定日期採購公告，日期動態替換 |
| 財政部稅務入口 | https://www.etax.nat.gov.tw/etwmain/tax-info/understanding/tax-saving-secret/qmJ2Q7p | 節稅制度 |
| 能源補助 | https://save3000.moeaea.gov.tw/subsidy02/tips/list.aspx | 補助條件 |
| 能源署公告 | https://www.moeaea.gov.tw/ECW/populace/Law/Content.aspx?menu_id=21985 | 能源規範 |

每日下載政府開放資料清冊，辨識新增及異動資料集，依資料集提供的下載網址繼續蒐集。OpenFun 為第三方 API，採購內容須回官方來源確認。標案預算不等於利潤，須核實截止日、資格、履約成本及決標條件。

### 2.2 股票、ETF、期貨及證券市場

| 來源 | 實際網址 | 蒐集內容 |
| --- | --- | --- |
| 證交所 API | https://openapi.twse.com.tw/ | 上市股票、ETF、交易資訊 |
| 證交所 API 完整清單 | https://openapi.twse.com.tw/v1/swagger.json | 自動發現 API |
| 上市股票每日行情 | https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL | 價格、成交量 |
| 上市公司基本資料 | https://openapi.twse.com.tw/v1/opendata/t187ap03_L | 公司、產業、上市資訊 |
| 櫃買中心 | https://www.tpex.org.tw/openapi/ | 上櫃、興櫃、債券 |
| 期貨交易所 | https://openapi.taifex.com.tw/ | 期貨、選擇權 |
| 期交所 API 清單 | https://openapi.taifex.com.tw/swagger.json | 自動發現交易資料 |
| 公開資訊觀測站 | https://mops.twse.com.tw/ | 公司公告、股利、增資 |
| 臺灣銀行 | https://rate.bot.com.tw/xrt?Lang=zh-TW | 外匯買賣價格 |

從 OpenAPI 清單動態發現資料入口；日行情不可直接視為可成交即時報價。

### 2.3 虛擬資產交易所

| 來源 | 實際網址 | 蒐集內容 |
| --- | --- | --- |
| MAX API 文件 | https://max.maicoin.com/documents/api | 交易規則及 API |
| MAX 交易對 | https://max-api.maicoin.com/api/v3/markets | 市場目錄 |
| MAX 費率 | https://max-api.maicoin.com/api/v2/vip_levels | 分級手續費 |
| BitoPro API 文件 | https://www.bitopro.com/ns/api-docs | 交易規則及 API |
| BitoPro 交易對 | https://api.bitopro.com/v3/provisioning/trading-pairs | 市場目錄 |
| BitoPro 訂單簿 | https://api.bitopro.com/v3/order-book/btc_twd | 買賣價格、深度，交易對動態替換 |
| BitoPro 費率限制 | https://api.bitopro.com/v3/provisioning/limitations-and-fees | 費率、最低交易量 |
| BitoPro 幣別資訊 | https://api.bitopro.com/v3/provisioning/currencies | 幣別及轉移資訊 |
| BitoPro 公告 | https://www.bitopro.com/ns/announcements | 新交易對、新制度 |
| CoinGecko | https://docs.coingecko.com/ | 全球市場及交易所發現 |

MAX、BitoPro 已是現有程式的研究對象。後續動態發現其他市場，先確認合法交易資格、交易及轉移費用、流動性、報價同時性、提領及結算條件。

### 2.4 統一發票、獎金及法定給付

| 來源 | 實際網址 | 蒐集內容 |
| --- | --- | --- |
| 統一發票開獎 | https://invoice.etax.nat.gov.tw/ | 獎項、獎金及領取條件 |
| 雲端發票專屬獎 | https://invoice.etax.nat.gov.tw/cloudNowNumber.html | 專屬獎及限制 |
| 電子發票開放資料 | https://www.einvoice.nat.gov.tw/portal/ods/ODS318E/einvoice_open_data | 公開統計資料 |
| 電子發票整合服務平台 | https://www.einvoice.nat.gov.tw/ | 發票制度、公告 |
| 台灣彩券 | https://www.taiwanlottery.com/ | 遊戲規則及獎金制度 |
| 台灣運彩 | https://www.sportslottery.com.tw/ | 遊戲規則 |
| 運彩投注規範 | https://member2.sportslottery.com.tw/zh-tw/about-us/135 | 兌付及資格限制 |
| 經濟部中小及新創企業署 | https://www.sme.gov.tw/ | 政府補助 |
| 勞動部 | https://www.mol.gov.tw/ | 就業相關給付 |

隨機獎金、確定給付、一般補助分開建模。隨機制度以實際獎金、機率、成本、期望值及風險分析，不能以最高獎金代替確定收益；合法取得及領取資格必須完整核實。

### 2.5 銀行、信用卡、支付及點數

| 來源 | 實際網址 |
| --- | --- |
| 樂天銀行活動總覽 | https://www.rakuten-bank.com.tw/portal/campaign/overview |
| 台北富邦外匯 | https://ebank.taipeifubon.com.tw/BFS/cdfqu/cdfqu006/CDFQU006_Home.faces |
| 土地銀行外匯 | https://rate.landbank.com.tw/zh-TW/Foreign |
| 第一銀行外匯 | https://www.firstbank.com.tw/sites/fcb/ForexInquiry |
| 中國信託 | https://www.ctbcbank.com/ |
| 國泰世華 | https://www.cathaybk.com.tw/ |
| 玉山銀行 | https://www.esunbank.com.tw/ |
| 台新銀行 | https://www.taishinbank.com.tw/ |
| LINE Pay | https://pay.line.me/ |
| 悠遊卡 | https://www.easycard.com.tw/ |
| 一卡通 | https://www.i-pass.com.tw/ |
| OPENPOINT | https://www.openpoint.com.tw/ |
| HAPPY GO | https://www.happygocard.com.tw/ |
| 長榮航空 | https://www.evaair.com/ |
| 中華航空 | https://www.china-airlines.com/ |

前四項已有現有程式來源。其餘為擬新增的來源入口。由活動索引、契約及公告頁取得信用卡回饋比例、額度、排除項目、點數取得與轉換、有效期限、轉讓限制、電子支付費用、儲值與提領、里程兌換及活動相容性。

### 2.6 商品及服務市場

| 來源 | 實際網址 |
| --- | --- |
| PChome | https://24h.pchome.com.tw/ |
| momo | https://www.momoshop.com.tw/ |
| 蝦皮 | https://shopee.tw/ |
| 露天 | https://www.ruten.com.tw/ |
| 比價網 | https://biggo.com.tw/ |
| 7-ELEVEN | https://www.7-11.com.tw/ |
| 全家便利商店 | https://www.family.com.tw/ |
| 既有商品價格資料 | https://discount.monsterport.com/ |

區分公開售價、實際成交價、可回收價格、庫存及運送成本；不能以售出標價當作可實現收入。待實測公開資料可取得性及存取規範。既有商品資料可作補充，不必重複蒐集。

## 3. 資料庫架構

實體上只建立一個 SQLite 資料庫 lab.sqlite，不需額外 Supabase、PostgreSQL、Firebase 或長期運作的資料庫伺服器。

| 資料表 | 儲存內容 |
| --- | --- |
| sources | 來源網址、更新頻率、授權 |
| source_links | 自動發現的新資料網址 |
| documents | 原始文件索引、雜湊、版本 |
| document_sections | 條文、段落、表格 |
| laws | 法律及行政命令主檔 |
| law_articles | 法規條文及歷史版本 |
| entities | 銀行、政府機關、企業、交易所 |
| resources | 現金、商品、點數、股票、權利 |
| rules | 統一規則及版本 |
| rule_conditions | 資格、前提、適用條件 |
| rule_effects | 規則產生的資源變化 |
| rule_restrictions | 禁止事項、互斥、次數限制 |
| rule_relations | 引用、例外及優先關係 |
| market_prices | 商品、外匯、股票等價格 |
| market_depth | 買賣數量及流動性 |
| evidence | 原文及證據定位 |
| opportunities | 候選商業機會 |
| opportunity_steps | 候選機會的完整步驟 |
| solver_results | Z3 模型、結果、反例及驗證 |
| tasks | 蒐集、解析及求解任務 |

文件與規則保留 valid_from、valid_to（實際生效期間）及 system_from、system_to（系統版本期間），另存來源時間、擷取時間、SHA-256、解析器版本及證據 ID。金額使用固定比例整數或精確有理數，未知值使用 NULL/UNKNOWN。

### 3.1 Google Drive 儲存結構

沿用已指定的唯一 Google Drive 目錄，不另存 HF；目錄識別碼與憑證只由既有 Actions Secrets 注入，不寫入文件、repo 或公開 log。

```text
LAB/
  database/
    lab.sqlite.zst
    manifest.json
  raw/
    laws/
    government/
    finance/
    markets/
    commerce/
  history/
    2026-12-15/
  solver/
    models/
    witnesses/
    counterexamples/
  reports/
    latest.json
    daily/
  runs/
    logs/
    manifests/
```

每次執行將 SQLite 下載到 Runner 本機；各工作機產生獨立資料批次，彙整機單獨寫入，避免共同修改遠端資料庫。完成後執行完整性檢查、checkpoint/backup、壓縮、上傳、SHA-256 及讀回驗證；以版本化檔案及 manifest 指向最新完整版本，失敗時保留上一版本。原始資料依雜湊去重，沿用既有不可覆寫 run 封存及保密規則。跨 Runner 交接使用指定 Drive 中的 run 專屬暫存區；不新增公開 artifacts。

## 4. 整體系統架構

```mermaid
flowchart TD
    A[政府／銀行／交易所／商品網站] --> B[01 資料蒐集與來源探索]
    B --> C[(02 原始資料與 SQLite／Google Drive)]
    C --> D[03 中文條款解析與 Rule IR 編譯]
    D --> E[04 資源與規則關聯圖]
    E --> F[05 Z3 自主聯合求解]
    F --> G[06 Python 獨立重算與 Z3 反例檢查]
    G --> H[研究報告及結果資料庫]
    G -->|缺失證據| B
    C -->|規則異動| E
```

## 5. 開源工具與官方網址

| 功能 | 工具 | 官方網址 |
| --- | --- | --- |
| 運算環境 | GitHub Actions | https://github.com/features/actions |
| 主要語言 | Python 3.12 | https://www.python.org/ |
| 資料庫 | SQLite | https://sqlite.org/ |
| 全文搜尋 | SQLite FTS5 | https://sqlite.org/fts5.html |
| Drive 讀寫 | rclone | https://rclone.org/drive/ |
| 一般爬蟲 | Requests | https://requests.readthedocs.io/ |
| HTML 解析 | Beautiful Soup | https://www.crummy.com/software/BeautifulSoup/ |
| 動態網頁 | Playwright | https://playwright.dev/python/ |
| PDF 解析 | pdfplumber | https://github.com/jsvine/pdfplumber |
| 掃描文件辨識 | PaddleOCR | https://github.com/PaddlePaddle/PaddleOCR |
| 本地語言模型候選 | Qwen3-4B | https://huggingface.co/Qwen/Qwen3-4B |
| CPU 模型推論 | llama.cpp | https://github.com/ggml-org/llama.cpp |
| 規則格式驗證 | Pydantic | https://docs.pydantic.dev/ |
| 關聯圖 | NetworkX | https://networkx.org/ |
| 核心求解器 | Microsoft Z3 | https://github.com/Z3Prover/z3 |
| Python Z3 套件 | z3-solver | https://pypi.org/project/z3-solver/ |
| 整數求解備援 | OR-Tools | https://developers.google.com/optimization |
| 後續形式化證明 | Lean 4 | https://lean-lang.org/ |
| 壓縮 | Zstandard | https://github.com/facebook/zstd |

初期不使用付費 LLM API、不租用 GPU。公開 repo 標準 Runner 可免費使用，但仍受平台額度、資源及使用條款約束：https://docs.github.com/en/actions 。CPU 本地模型需實測記憶體、速度及繁中抽取正確率，未達標時使用確定性解析及人工核實，不冒充全自動理解。

## 6. 法律及規則轉成程式

Z3 不直接閱讀中文法律。建立統一 Rule IR（Rule Intermediate Representation），由可驗證解析器將法律、契約、市場資料轉成同一格式。

| 欄位 | 用途 |
| --- | --- |
| subject | 可執行主體 |
| action | 行為 |
| inputs | 投入資源 |
| outputs | 產出資源 |
| conditions | 成立前提 |
| prohibitions | 禁止事項 |
| exceptions | 例外條款 |
| limits | 次數及金額上限 |
| settlement | 結算時間 |
| obligations | 後續義務 |
| valid_from | 生效日期 |
| valid_to | 失效日期 |
| evidence | 原始網址、條文、版本 |

### 6.1 規則抽取示例（合成資料，非真實活動）

原始條款：「符合資格者支付100元可獲得120點，每月限一次，點數不得轉讓。」

```json
{
  "subject": "eligible_person",
  "action": "purchase_points",
  "inputs": [{"resource":"TWD","amount":100}],
  "outputs": [{"resource":"POINT","amount":120}],
  "conditions": [{"predicate":"eligible","status":"UNKNOWN"}],
  "prohibitions": ["transfer_points"],
  "limits": [{"period":"month","max_uses":1}],
  "cash_realization": "UNKNOWN",
  "evidence": {"synthetic":true}
}
```

編譯條件包括 eligible == True、monthly_uses <= 1、transferable == False、cash_cost == 100、points_received == 120。點數無合法可實現現金證據，不能當成現金獲利。

結構化 API 直接 Python 解析；中文文件先確定性解析，再以候選 CPU 語言模型抽取 JSON Schema；所有數字、日期、否定及例外須對應原文證據。三態 TRUE/FALSE/UNKNOWN；未知的必要條件或可能適用的禁止事項不得無聲略過。例外、優先及互斥編譯依 LAB.md 的既有語義。

## 7. Z3 執行及求解

直接在 GitHub Actions Ubuntu CPU Runner 執行，不需 Z3 伺服器或 AI API。現有 requirements.txt 已指定：

```bash
pip install z3-solver==4.13.4.0
```

官方教學：https://microsoft.github.io/z3guide/

| 工作 | Z3 作用 |
| --- | --- |
| 行為搜尋 | 決定執行哪些規則 |
| 順序搜尋 | 決定規則執行順序 |
| 數值求解 | 決定各步驟金額及數量 |
| 限制驗證 | 資格、額度、禁止、義務 |
| 反例搜尋 | 尋找使獲利不成立的條件 |

### 7.1 聯合有界搜尋

將資源與動作建成雙分圖，以保守可達性預篩並獨立召回禁止、義務及例外。求解器同時選擇每步動作、金額、數量、時間與狀態；不預先寫死 A→B→C 路徑。初期探索 2–6 步，範圍及超時皆需記錄；不得把有限搜尋當成全域證明。

主要約束：期末可用 TWD 大於期初、所有費用及稅費計入、未清償義務為零、同一人下一輪資格仍成立、所有適用法律及契約限制成立、資源守恆、額度及實際可成交容量成立。純整數排程可評估 CP-SAT；混合邏輯、有理數與反例查詢由 Z3 處理。

淨現金＝期末可用現金－期初可用現金－尚未支付的必要成本與負債，避免重複扣除。不可把不確定的未來價格、點數或中獎當作保證收益。

### 7.2 驗證

| Z3 狀態 | 意義 |
| --- | --- |
| SAT | 在目前模型中存在可行解 |
| UNSAT | 在目前模型及搜尋範圍內無可行解 |
| UNKNOWN | 超時或無法判定 |

SAT 不代表現實必定獲利。須由獨立 Python 模擬器重算、查核原始證據及資料時效，並以 Z3 搜尋反例；法律與契約有重要疑義則標示條件式或待專業審查。實際成交及資格不能由求解器自行假設。

## 8. GitHub Actions 執行流程

建議將集中於 lab.yml 的工作拆成四階段，仍由同一 run 編排、同一 concurrency group 控制正式資料庫寫入。

| 階段 | Runner 規劃 | 工作 |
| --- | --- | --- |
| 01 資料蒐集 | 5 台並行 | 法律政府、銀行支付、股票金融、虛擬資產、商品及其他資料 |
| 02 資料庫更新及規則編譯 | 1 台 | 合併 SQLite、去重、版本差異、規則抽取及資源關聯 |
| 03 Z3 搜尋及求解 | 最多 10 台並行 | 依資源關聯及目標拆分，不依產業隔離 |
| 04 驗證、報告及儲存 | 1 台 | 重算、反例、報告、Drive 上傳驗證 |

工作機不共同寫同一 SQLite。階段交接包含 run ID、來源清單、成功／失敗狀態及雜湊，僅彙整機更新正式版本。

### 8.1 建議排程（台灣時間）

| 時間 | 工作 |
| --- | --- |
| 每日 06:00 | 法律、政府、銀行及企業規則更新 |
| 每日 18:00 | 市場及商品資料更新 |
| 更新完成後 | 規則編譯及受影響候選重算 |
| 每週日 | 既有規則全量重新搜尋 |
| 手動觸發 | 指定來源或研究目標 |

即時市場機會必須另作近時點報價重驗，不能單靠每日快照。第一版不做全天候高頻交易。

## 9. 每日研究報告

| 項目 | 內容 |
| --- | --- |
| 新資料來源 | 新網站及 API |
| 新規則 | 新增可供求解的規則 |
| 異動規則 | 法律、費率、契約改變 |
| 新商業機會 | 新可行候選及完整步驟 |
| 已核實結果 | 完整核實的正向現金流 |
| 條件式結果 | 尚缺證據的候選 |
| 失效機會 | 規則變動而不再成立 |
| 求解覆蓋率 | 規則數、步數、組合、截斷及逾時 |
| 待研究項目 | 資料缺漏、下一步補查 |

每項候選列出本金、收入、逐項費用及稅費、淨額、回收時間、重複條件、容量、證據、求解見證及獨立重算結果。依可重複、定期重置、有限次數、一次性及其他經濟效益排序。無符合條件的結果就報告零項，不捏造收益。

## 10. 既有程式與架構缺口

以下為撰寫 PRD 時對既有核心程式的檢查結果，而非新一輪實際執行驗收。

| 功能 | 狀態 |
| --- | --- |
| GitHub Actions | 已實作 |
| Google Drive 讀寫程式 | 已實作 |
| Z3 Python 有界引擎 | 已實作 |
| 政府資料來源探索 | 已實作 |
| 虛擬資產市場蒐集 | 已實作 |
| 政府標案分析 | 部分完成 |
| 銀行活動分析 | 部分完成 |
| 股票資料蒐集 | 部分完成 |
| 統一 SQLite 持久化資料庫 | 尚未建立 |
| 全國法規條文資料庫 | 尚未完成 |
| 通用 Rule IR 編譯器 | 尚未完成 |
| 中文法律自動理解 | 尚未完成 |
| 跨產業聯合求解 | 尚未完成 |
| 自動增量求解 | 尚未完成 |
| 通用反例檢查 | 尚未完成 |

## 11. 實作順序及驗收

| 階段 | 具體交付 |
| --- | --- |
| P0 | 建立 SQLite、20 張表、Drive 持久化及完整性驗證 |
| P1 | 匯入全國法律與行政命令，含 https://data.gov.tw/dataset/18289 及 https://data.gov.tw/dataset/18290 |
| P2 | 既有銀行、政府、市場爬蟲全部接入資料庫；新增發票、彩券、商品 adapter |
| P3 | 通用 Rule IR、三態條件、禁止及例外編譯器 |
| P4 | 資源與規則關聯圖及安全預篩 |
| P5 | 通用跨領域 Z3 聯合求解器及獨立重算 |
| P6 | 自動探索、增量更新、失效處理及反例檢查 |
| P7 | 每日報告、來源覆蓋清冊、成果查詢 |

MVP 必須以實際公開資料在 Actions 完成蒐集、持久化、規則編譯、求解與報告。每個領域分開呈現來源成功率、規則數、求解範圍及結果，特別涵蓋法律、統一發票、公益彩券、運動彩券、商品、銀行及市場。不得以單次 run 成功或合成單元測試代替真實資料驗收。

本 PRD 最優先為統一資料庫及 Rule IR，避免新增互相獨立的研究程式而無法跨域聯合求解。表數、Runner 數量、排程及 CPU 模型均為提案，尚需效能實測。所有來源網址並非都已完成爬取測試。本文不包含私人 Drive 位置及授權內容。

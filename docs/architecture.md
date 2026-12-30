# 架構地圖

資料從三個來源進來，原樣存一份，整理成商品表，再經過規則檢查、LLM 建議和人核准，最後在本機網頁上給人查；搜尋的排序品質用檢索評估量。每完成一個 slice 就更新這一頁。

```mermaid
flowchart LR
  subgraph 來源
    O["① 開放資料<br/>每日完整快照"]
    L["② 申報網列表<br/>每日增量"]
    D["③ 申報網詳細<br/>背景補抓"]
  end
  subgraph 存放["PostgreSQL（docker compose）"]
    RAW[("raw.open_snapshot<br/>每次載入的紀錄 ✅")]
    STG[("staging.open_product<br/>這次的快照 ✅")]
    PROD[("core.product_version<br/>SCD Type 2 ✅")]
    VIEW[("core.product／product_public<br/>目前版本、遮個資 ✅")]
    LST[("core.registry_listing<br/>上架狀態、更新時間 ✅")]
    ENR[("core.product_enriched<br/>① 接 ② ✅")]
    NUT[("core.nutrient_value<br/>product_nutrient ✅")]
    REV[("review.issue<br/>待審清單 ✅")]
    SUG[("review.suggestion<br/>review.decision<br/>建議和決定 ✅")]
    CUR[("core.nutrient_curated<br/>核准後寫回的值 ✅")]
    LG[("langgraph schema<br/>暫停中的流程 ✅")]
  end
  API[["OpenAI gpt-5.4-mini<br/>每天最多 200 萬 token ✅"]]
  PH[["data/photos/<br/>包裝照片 ✅"]]
  SNAP[["data/raw/open/日期/<br/>快照檔案 ✅"]]
  RPT[["data/reports/<br/>快照報告 ✅"]]
  O -->|"petfood fetch-open ✅"| SNAP
  SNAP -->|"petfood report-open ✅"| RPT
  SNAP -->|"petfood load-open ✅"| STG
  STG -->|比對 hash| PROD
  STG --> RAW
  PROD --> VIEW
  L -->|"petfood fetch-list ✅<br/>完整照編號、增量照更新時間"| LFILES[["data/raw/list/執行時間/ ✅"]]
  LFILES -->|"petfood load-list ✅（upsert）"| LST
  VIEW --> ENR
  LST --> ENR
  ENR -->|"petfood report-coverage ✅"| RPT
  D -->|"petfood fetch-detail ✅<br/>平日晚上、週末；每筆間隔 3 秒"| DFILES[["data/raw/detail/<br/>原始 JSON（去掉 base64）✅"]]
  D --> PH
  DFILES --> DET[("core.detail_fetch<br/>product_detail／maker／photo ✅")]
  AFD{{"Airflow petfood_detail_backfill ✅<br/>每小時 300 筆"}} -.-> D
  PROD -->|"petfood parse-nutrition ✅<br/>營養成分文字 → 數值"| NUT
  NUT -->|"petfood check-rules ✅<br/>R1～R6"| REV
  ENR --> REV
  REV -->|"petfood suggest --limit N ✅<br/>LangGraph：propose → 檢查"| SUG
  API -.->|"只讀原文、逐字引用"| SUG
  SUG -.->|"interrupt 暫停"| LG
  SUG -->|"petfood review ✅<br/>人核准 → write_back"| CUR
  CUR -->|"product_nutrient 優先用核准值"| NUT
  NUT -.->|"重跑規則：問題自動解決"| REV
  DET -->|"petfood eval-llm ✅<br/>表格當標準答案"| RPT
  WEB[["本機網頁 petfood serve ✅<br/>搜尋、商品頁三層、用一句話找"]]
  NLQ[("search.nl_query<br/>問句 → 條件、回答（快取）✅")]
  EMB[("search.product_embedding<br/>pgvector halfvec(1536) ✅")]
  EAPI[["OpenAI text-embedding-3-small<br/>104,745 筆，約 US$0.32 ✅"]]
  VIEW -->|"petfood embed --limit N"| EMB
  EAPI -.-> EMB
  WEB -->|"/ask：LLM 轉條件 → SQL 篩 → 相似度排 → LLM 附引用回答"| NLQ
  API -.->|"條件、回答"| NLQ
  EMB -.->|"模糊需求排序"| WEB
  VIEW -->|"申報原文（遮個資）"| WEB
  NUT -->|"自動整理、乾物比"| WEB
  REV -->|"疑點（R1～R5）"| WEB
  CUR -->|"人工確認"| WEB
  subgraph 評估["檢索評估（slice 10）"]
    GOLD[["evals/nl_search_gold.jsonl<br/>37 題 ✅"]]
    SYS[["7 種做法 A／B／B2／C／D0／D／E<br/>petfood eval-retrieval-run ✅"]]
    IDX[["data/index/<br/>BM25 索引（兩字一組、jieba）✅"]]
    RR[["bge-reranker-v2-m3<br/>本機 CPU ✅"]]
    RUN[("search.eval_run／eval_ranking<br/>每題每做法的名單 ✅")]
    LAB[("search.relevance_label<br/>rule／llm:claude／llm:openai／human ✅")]
    CL[["claude -p（Claude Sonnet）<br/>評分員 ✅"]]
    LBL[["/label 作者盲標 ✅"]]
  end
  GOLD --> SYS
  VIEW --> IDX --> SYS
  EMB -.-> SYS
  RR -.->|"E：D 的前 50 筆重排"| SYS
  SYS --> RUN
  RUN -->|"前 20 名聯集＝標註池<br/>違反條件 → 規則給 0"| LAB
  CL -.->|"petfood eval-retrieval-judge"| LAB
  LBL --> LAB
  LAB -->|"petfood eval-retrieval-report<br/>nDCG@10、κ、排列檢定"| RPT
  AF{{"Airflow petfood_daily ✅<br/>每天 06:17"}} -.-> O
  AF -.-> L
```

## 元件

| 元件 | 做什麼 | 技術 | 為什麼選它 | 狀態 |
|---|---|---|---|---|
| 抓 ① 開放資料（`src/petfood/open_data.py`） | 用 `$top`／`$skip` 分頁抓完整快照，每頁原樣存檔，附抓取紀錄 | Python、httpx | 開放資料沒有更新時間，只能整份抓再比對；一次只要 11 個請求。先寫進 `日期.partial/`，抓完才改名，所以沒有 `.partial` 的資料夾一定是完整的 | 完成（slice 1） |
| 快照檔案（`data/raw/open/<日期>/`） | 11 個 `page-NN.json`、`fetch_log.jsonl`、`manifest.json` | 檔案系統 | 原樣保存，之後的步驟都能從原始位元組重跑；PostgreSQL 的 raw 層在 slice 2 從這裡載入 | 完成（slice 1） |
| 快照報告（`src/petfood/profile.py`） | 總筆數、重複編號、逐欄空白數、跟另一份快照比對新增／消失／改變 | Python 標準函式庫 | 每次抓完先確認資料長得跟預期一樣，欄位變了或筆數掉了會馬上看到 | 完成（slice 1） |
| 抓 ② 申報網列表（`src/petfood/registry_list.py`） | 完整抓取照食品編號排序翻 514 頁；增量照更新時間抓到「上次最新往前一天」就停；每頁間隔 3 秒 | Python、httpx | 只有它有上架狀態和更新時間，而且不夾照片。照更新時間翻頁會因同分漏抓，所以完整抓取改照編號（ADR 0002） | 完成（slice 3） |
| 列表狀態（`core.registry_listing`，`load_list.py`） | 一個食品編號一列，存最新的上架狀態、更新時間、業者；upsert，只讓比較新的蓋掉舊的 | PostgreSQL `ON CONFLICT` | 增量和完整抓取的資料可以任意順序載入，結果都一樣；最新的更新時間就是下次增量的 watermark | 完成（slice 3） |
| 合併視圖（`core.product_enriched`） | ① 的目前版本 LEFT JOIN ② 的狀態 | PostgreSQL view | 用食品編號接起來，兩邊的欄位一次查得到；② 沒有的商品狀態欄位是 NULL | 完成（slice 3） |
| 來源對照報告（`petfood report-coverage`） | 兩邊都有、只在 ①、只在 ②、品名不同的筆數和例子 | SQL FULL JOIN | 兩個來源對不上的地方，是第一批要給規則檢查的問題 | 完成（slice 3） |
| 抓 ③ 申報網詳細（`src/petfood/registry_detail.py`） | 補英文品名、製造廠、照片；只在離峰時段（平日 19:00～08:00 和週末）跑，每筆間隔 3 秒，連續失敗 3 次或硬碟剩不到 30 GB 就停 | Python、httpx | 這三樣只有詳細頁有，每筆都夾照片（實測平均 1.2 MB），所以要慢、要能中斷續抓 | 完成（slice 5） |
| 抓取紀錄（`core.detail_fetch`） | 每個問過的食品編號一列：成功或查無、位元組數、原始檔路徑 | PostgreSQL | 下次只挑還沒問過的，所以隨時可以中斷；查無的不會一直重問 | 完成（slice 5） |
| 詳細欄位（`core.product_detail`、`core.product_maker`） | 英文品名、條碼、表格式營養成分、包裝規格、製造廠和代工步驟 | PostgreSQL JSONB | 表格式營養成分是第 6、7 個 slice 的標準答案；製造廠可以回答「同一家代工廠還做了哪些」 | 完成（slice 5） |
| 補抓排程（`dags/petfood_detail_backfill.py`） | 每小時第 23 分，在允許時段內補 300 筆，不在時段就跳過 | Airflow | 跟每日 DAG 的列表抓取共用 `petfood_registry` pool，不會同時打申報網 | 完成（slice 5） |
| 資料庫（`docker-compose.yml`、`docker/db.Dockerfile`） | PostgreSQL 17 加 pgvector，本機 5434 埠；另有 `petfood_test`、`airflow` 兩個資料庫 | Docker Compose | 一行指令就有跟別人一樣的資料庫；資料放在 volume，容器重建不會不見。pgvector 用 apt 裝在同一個官方映像檔上（slice 9），資料 volume 不用搬 | 完成（slice 2、9） |
| migration（`src/petfood/migrations/`、`db.py`） | 編號的 SQL 檔依序執行一次，記在 `meta.schema_migration` | SQL、psycopg 3 | 資料庫結構跟程式一起進版控，任何環境跑 `petfood db-migrate` 都會長得一樣 | 完成（slice 2） |
| 載入紀錄（`raw.open_snapshot`） | 每份快照載入一次，記筆數和新增、修改、消失數 | PostgreSQL | 一眼看出每天變了多少；同一天重載會被擋下 | 完成（slice 2） |
| 暫存區（`staging.open_product`） | 這次要載入的快照，用 COPY 一次寫入 10 萬筆 | PostgreSQL COPY | 先整批放進資料庫，再用 SQL 跟現有版本比，比一筆一筆在 Python 比快得多 | 完成（slice 2） |
| 商品歷史（`core.product_version`，`load_open.py`） | 每個商品的每個版本，記生效期間；內容的 hash 變了才加新版本 | PostgreSQL JSONB、SCD Type 2 | 每日快照比對產生變動，看得到商品哪天改了什麼；原始 JSON 整筆存，欄位不用事先定死 | 完成（slice 2） |
| 商品視圖（`core.product`、`core.product_public`） | 目前版本、欄位改成好讀的名字；public 版把個人申報者姓名遮掉 | PostgreSQL view | 查詢的人不用懂 JSONB；遮罩寫在資料庫裡，不靠每個用的人記得 | 完成（slice 2） |
| 營養成分解析（`src/petfood/nutrition.py`、`nutrition_store.py`） | 把自由文字拆成營養素、數值、單位、上下限、基準（每 100 公克或每份），換算成每 100 公克；每個商品版本只解析一次，解析器改版就全部重來。正規化時記下每個字在原文的位置，頁面的「原文」欄從原始字串切 | Python 正則表達式 | 寫法沒有統一格式但有規律；規則式結果可重現、跑 10 萬筆只要 18 秒。用 ③ 的表格當標準答案，1,866 個數值全對 | 完成（slice 6）；slice 10 補灰分和名稱夾空格的寫法。標準答案擴大到 1.3 萬筆後只有 54%，多半是沒寫基準的文字，待另開 slice |
| 解析器評估（`nutrition_eval.py`，`petfood eval-nutrition`） | 拿 ③ 拆好的表格跟解析器從 ① 文字抽出的值比對，分 match、wrong、missed | Python | 第一次量只有 83.1%，抓出三個單元測試沒想到的 bug | 完成（slice 6） |
| 規則和待審清單（`src/petfood/rules.py`、`review.issue`） | R1～R6 找問題，同一個商品、規則、欄位一列；每天重跑時更新、修好的自動標成已解決、再出現就重新打開 | Python、PostgreSQL upsert | 規則只判斷、不修改；用 upsert 同步，所以重跑不會重複，也看得到每個問題第一次和最後一次出現的時間 | 完成（slice 6） |
| LLM 呼叫（`src/petfood/llm.py`） | 唯一的 LLM 入口：重試、中文錯誤、OpenAI 相容的 base URL、呼叫間隔、每日 token 上限，用量記在 `data/logs/llm_usage.jsonl` | openai SDK、pydantic | 所有呼叫走同一個地方，成本和錯誤處理只寫一次。每天到 200 萬 token 就停，因為超過免費額度的那一筆會全額計費（ADR 0003） | 完成（slice 7） |
| 建議和檢查（`src/petfood/suggest.py`） | 模型讀原文給 extract／no_value／unreliable，附逐字引用；換算用解析器的程式。檢查：引用在原文裡、數字在引用裡、問題消失且沒有新問題、不可信只能標相關的營養素 | pydantic、`rules.check_nutrients` | 模型只讀不算，算的部分用已經 eval 過的程式；驗證跟每日規則是同一份程式，標準一致 | 完成（slice 7） |
| 審核流程（`src/petfood/review_flow.py`） | propose → interrupt 等人 → write_back；一個建議一個 thread，checkpoint 存在 `langgraph` schema；決定先存再恢復，當掉後下次接著走完 | LangGraph、langgraph-checkpoint-postgres | interrupt 正好是「寫回前停下來等人」；checkpoint 跟資料放同一個 PostgreSQL，不用多一個服務。決定存在自己的表，LangGraph 只管暫停和恢復 | 完成（slice 7） |
| 建議、決定、寫回的表（migration 006） | `review.suggestion`（ai_output 和 final_output 都留）、只新增不修改的 `review.decision`、`core.nutrient_curated`；`core.product_nutrient` 改成核准值優先 | PostgreSQL、CHECK 限制 | 原始資料和解析結果都不改，核准值綁商品版本，出新版本就自動失效；「退回要理由」也由資料庫擋 | 完成（slice 7） |
| 終端機審核（`src/petfood/review.py`，`petfood review`） | 逐筆看原文、建議、檢查結果，核准／修改（在編輯器改 JSON，改完再檢查）／退回（要理由）／跳過；開始前用當下的檢查重新檢查待審建議 | Python | MVP 先求能用；決定存在 PostgreSQL，跟資料在同一個交易裡 | 完成（slice 7） |
| LLM 評估（`src/petfood/llm_eval.py`，`petfood eval-llm`） | 用申報網表格當標準答案，分三類量：讀到數值、空白格不亂填、沒列的不亂填，加上上下限 | `numeric_match` | 跟解析器同一份標準答案；空標準答案量「該拒答時拒答」 | 完成（slice 7） |
| 資料準備（`src/petfood/catalog.py`） | 搜尋（品名和原料一起查、犬貓和種類篩選、品名符合的排前面）；商品頁三層：申報原文、自動整理（解析值、未標示、乾物比、疑點）、人工確認（核准值和原文對照）；版本紀錄 | SQL、Python | 頁面該說什麼都在這裡決定，可以直接測，不經過 HTTP。只讀 `product_public`（已遮個資）和核准後的表，從不讀 `review.suggestion`，所以還沒核准的建議不可能出現在頁面上。只顯示 ① 開放資料的欄位；②③ 只用於內部比對和評估 | 完成（slice 8） |
| 本機網頁（`src/petfood/web.py`、`templates/`，`petfood serve`） | 在伺服器端把資料套進 HTML 模板；每頁有免責文字和開放資料顯名聲明 | FastAPI、Jinja2、uvicorn | 比 React 這類前端框架少一整套建置工具，原型改得快。每個請求開一個短連線，一個人用夠了，不用連線池 | 完成（slice 8） |
| 原料群組（`src/petfood/ingredients.py`） | 14 群（魚類、蝦蟹貝類、雞、火雞、牛、豬、羊、鴨、鹿、馬、蛋、乳製品、穀物、大豆），一個正規表達式在 Python 和 PostgreSQL 都能用 | 正規表達式（lookahead／lookbehind） | 「不要魚」要能在 SQL 精確篩，也要能在 Python 重新檢查；陷阱照正式資料排除（牛磺酸 19,484 筆、馬鈴薯 7,181 筆） | 完成（slice 9）；slice 10 把穀物群組比對到的每個詞依商品數審過一次，「無穀」商品被判含穀物從 750 降到 189 筆 |
| 自然語言搜尋（`src/petfood/nlsearch.py`，`/ask`、`petfood ask`） | LLM 把一句話轉成條件（只讀句子）→ SQL 套用每個精確條件並附「為什麼符合」→ 模糊需求用向量相似度排 → LLM 只根據檢索到的商品寫回答；引用要逐字在原文、不能有療效說法，沒過就不顯示；問句和回答存在 `search.nl_query` 當快取 | gpt-5.4-mini、pydantic、SQL | 否定（不要魚）和數值（磷 ≤ 1%）是向量搜尋的弱點（自然語言搜尋調查結論 1），交給 SQL 才能驗證；LLM 只負責理解句子和寫說明，不負責判斷符不符合 | 完成（slice 9）；slice 10 量過：排除式問句 nDCG@10 0.878，一般混合 RAG 0.146。解析快取的 key 改成包含 prompt |
| 向量（`src/petfood/embeddings.py`，`petfood embed`，migration 008） | 每個目前的商品一個向量（品名、種類、適用、原料前 300 字）；文字沒變就不重算；批次各自 commit，可中斷 | pgvector 1.0（自訂映像檔 `docker/db.Dockerfile`）、OpenAI text-embedding-3-small | 本機模型實測太慢、品質差；3-small 預估全部約 US$0.67（實際 US$0.32）。不建 HNSW：先篩再精確排，10 萬筆不需要近似索引 | 完成（slice 9）；2026-12-17 全部 104,745 筆，1,595 萬 token、約 US$0.32，表 436 MB |
| 自然語言搜尋 eval（`src/petfood/nlsearch_eval.py`，`petfood eval-search`） | 30 句標準問句（`evals/nl_search_gold.jsonl`，草稿，尚待最後確認）：逐欄位比對條件、每筆結果用 Python 重新檢查、回答過檢查的比例 | Python | 條件解析對了，結果就可以驗證；跟 slice 6、7 一樣用標準答案量 | 完成（slice 9） |
| 檢索評估（`src/petfood/retrieval_eval.py`，`petfood eval-retrieval-run／judge／report`，migration 009、010） | 37 題跑 7 種做法，每種前 20 名合成標註池；違反條件的由規則給 0，其餘由 LLM 評 0／1／2，作者盲標 148 對校準；報 nDCG@10、P@10、MRR@10、違反條件、Judged@10，6 個事先寫好的比較 | Python、PostgreSQL | TREC 的 pooling：一題有上萬個候選，只標可能進前 10 名的；規則層用的是跟網站同一份程式，判得準又不花錢。分數存資料庫，重跑報告不用再打 API（ADR 0004） | 完成（slice 10）；全部 37 題 nDCG@10：C 0.350、D 0.774、E 0.809（暫定：分數來自 LLM 評分員，人工校準進行中，17／148 對） |
| 關鍵字搜尋（`src/petfood/lexical.py`） | 做法 B、B2：中文兩字一組，或 jieba 加繁體詞典和從原料欄整理出的詞；BM25 索引依文字和斷詞方式快取在 `data/index/` | bm25s、jieba | 要跟「一般的混合 RAG」比，就要做一個合理的版本；不另外架 Elasticsearch，一個比較組不值得多一個服務 | 完成（slice 10） |
| Reranker（`src/petfood/rerank.py`） | 做法 E：D 的前 50 筆用 cross-encoder 重排，只在有模糊需求、沒有指定排序時 | fastembed、bge-reranker-v2-m3-int8（ONNX，CPU） | 免費、資料不出本機，先量值不值得；比 D 高 0.035 但不顯著，p95 延遲 9.1 秒，所以網站沒開 | 完成（slice 10），只用在評估 |
| 評估指標和統計（`src/petfood/ir_metrics.py`） | nDCG、P@k、MRR、Judged@k；Cohen's κ（含 quadratic 加權）、Krippendorff α、以題目重抽的 bootstrap；配對排列檢定、Holm 校正 | numpy | 每個都是幾行的純函式，好測、好解釋；α 跟 `krippendorff` 套件對過答案 | 完成（slice 10） |
| Claude 評分員（`src/petfood/claude_cli.py`） | 用 `claude -p` 呼叫 Claude Sonnet：關掉工具、專案設定、MCP、對話紀錄，輸出限定 JSON schema 再用 pydantic 驗證；失敗重試 3 次，用量記在 `llm_usage.jsonl` | Claude Code CLI、subprocess | 不需要另外的 API 金鑰；評分員跟被測的網站（OpenAI）不同家，避開自己評自己 | 完成（slice 10）；1,759 對、0 錯誤，換算定價 US$13 |
| 標註頁（`/label`，`templates/label.html`） | 作者照固定順序盲標，看不到規則和 LLM 的分數；排序題顯示中位數當參考 | FastAPI、Jinja2 | 跟 LLM 看到的資訊一樣，一致度才比得公平 | 完成（slice 10） |
| 每日排程（`dags/petfood_daily.py`、`src/petfood/pipeline.py`） | 每天 06:17 依序跑 ① 抓取、載入，② 抓取（平日增量、週日完整）、載入，產生對照報告；失敗重試 2 次 | Airflow 3.2.1、LocalExecutor、Docker Compose | task 只呼叫 `pipeline.py` 的函式，每一步都可以重跑；打申報網的 task 放在只有 1 個名額的 pool，不會同時發兩個請求 | 完成（slice 4） |
| Airflow 映像檔（`docker/airflow.Dockerfile`） | 官方映像檔加上 `petfood` 套件和 psycopg 3 | Docker | task 直接 import 專案程式；用 `--no-deps` 保留 Airflow 自己鎖定的套件版本 | 完成（slice 4） |
| 照片（`data/photos/`、`core.product_photo`） | base64 解碼後存成檔案，資料庫只記路徑、大小、sha256 | 檔案系統 | 全部估計 35～90 GB，放資料庫太重；sha256 可以驗證檔案沒壞、也找得到重複的照片 | 完成（slice 5） |

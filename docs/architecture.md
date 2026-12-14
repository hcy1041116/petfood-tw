# 架構地圖

資料從三個來源進來，原樣存一份，整理成商品表，再經過規則檢查、LLM 建議和人核准。每完成一個 slice 就更新這一頁。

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
  end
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
  REV -->|LLM 建議值| REV
  REV -->|人核准後寫回| PROD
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
| 資料庫（`docker-compose.yml`） | PostgreSQL 17，本機 5434 埠；另有 `petfood_test`、`airflow` 兩個資料庫 | Docker Compose | 一行指令就有跟別人一樣的資料庫；資料放在 volume，容器重建不會不見 | 完成（slice 2） |
| migration（`src/petfood/migrations/`、`db.py`） | 編號的 SQL 檔依序執行一次，記在 `meta.schema_migration` | SQL、psycopg 3 | 資料庫結構跟程式一起進版控，任何環境跑 `petfood db-migrate` 都會長得一樣 | 完成（slice 2） |
| 載入紀錄（`raw.open_snapshot`） | 每份快照載入一次，記筆數和新增、修改、消失數 | PostgreSQL | 一眼看出每天變了多少；同一天重載會被擋下 | 完成（slice 2） |
| 暫存區（`staging.open_product`） | 這次要載入的快照，用 COPY 一次寫入 10 萬筆 | PostgreSQL COPY | 先整批放進資料庫，再用 SQL 跟現有版本比，比一筆一筆在 Python 比快得多 | 完成（slice 2） |
| 商品歷史（`core.product_version`，`load_open.py`） | 每個商品的每個版本，記生效期間；內容的 hash 變了才加新版本 | PostgreSQL JSONB、SCD Type 2 | 每日快照比對產生變動，看得到商品哪天改了什麼；原始 JSON 整筆存，欄位不用事先定死 | 完成（slice 2） |
| 商品視圖（`core.product`、`core.product_public`） | 目前版本、欄位改成好讀的名字；public 版把個人申報者姓名遮掉 | PostgreSQL view | 查詢的人不用懂 JSONB；遮罩寫在資料庫裡，不靠每個用的人記得 | 完成（slice 2） |
| 營養成分解析（`src/petfood/nutrition.py`、`nutrition_store.py`） | 把自由文字拆成營養素、數值、單位、上下限、基準（每 100 公克或每份），換算成每 100 公克；每個商品版本只解析一次，解析器改版就全部重來 | Python 正則表達式 | 寫法沒有統一格式但有規律；規則式結果可重現、跑 10 萬筆只要 18 秒。用 ③ 的表格當標準答案，1,866 個數值全對 | 完成（slice 6） |
| 解析器評估（`nutrition_eval.py`，`petfood eval-nutrition`） | 拿 ③ 拆好的表格跟解析器從 ① 文字抽出的值比對，分 match、wrong、missed | Python | 第一次量只有 83.1%，抓出三個單元測試沒想到的 bug | 完成（slice 6） |
| 規則和待審清單（`src/petfood/rules.py`、`review.issue`） | R1～R6 找問題，同一個商品、規則、欄位一列；每天重跑時更新、修好的自動標成已解決、再出現就重新打開 | Python、PostgreSQL upsert | 規則只判斷、不修改；用 upsert 同步，所以重跑不會重複，也看得到每個問題第一次和最後一次出現的時間 | 完成（slice 6） |
| LLM 補值 | 對規則抓到的問題提出建議值和理由 | LangGraph | 寫回前要停下來等人核准，LangGraph 的 interrupt 就是做這件事 | 規劃中 |
| 每日排程（`dags/petfood_daily.py`、`src/petfood/pipeline.py`） | 每天 06:17 依序跑 ① 抓取、載入，② 抓取（平日增量、週日完整）、載入，產生對照報告；失敗重試 2 次 | Airflow 3.2.1、LocalExecutor、Docker Compose | task 只呼叫 `pipeline.py` 的函式，每一步都可以重跑；打申報網的 task 放在只有 1 個名額的 pool，不會同時發兩個請求 | 完成（slice 4） |
| Airflow 映像檔（`docker/airflow.Dockerfile`） | 官方映像檔加上 `petfood` 套件和 psycopg 3 | Docker | task 直接 import 專案程式；用 `--no-deps` 保留 Airflow 自己鎖定的套件版本 | 完成（slice 4） |
| 照片（`data/photos/`、`core.product_photo`） | base64 解碼後存成檔案，資料庫只記路徑、大小、sha256 | 檔案系統 | 全部估計 35～90 GB，放資料庫太重；sha256 可以驗證檔案沒壞、也找得到重複的照片 | 完成（slice 5） |

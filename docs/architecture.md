# 架構地圖

資料從三個來源進來，原樣存一份，整理成商品表，再經過規則檢查、LLM 建議和人核准。每完成一個 slice 就更新這一頁。

```mermaid
flowchart LR
  subgraph 來源
    O["① 開放資料<br/>每日完整快照"]
    L["② 申報網列表<br/>每日增量"]
    D["③ 申報網詳細<br/>背景補抓"]
  end
  subgraph 存放["PostgreSQL"]
    RAW[("raw<br/>原樣落地")]
    PROD[("商品表<br/>SCD Type 2")]
    REV[("待審清單")]
  end
  PH[["data/photos/<br/>包裝照片"]]
  SNAP[["data/raw/open/日期/<br/>快照檔案 ✅"]]
  RPT[["data/reports/<br/>快照報告 ✅"]]
  O -->|"petfood fetch-open ✅"| SNAP
  SNAP -->|"petfood report-open ✅"| RPT
  SNAP --> RAW
  L --> RAW
  D --> RAW
  D --> PH
  RAW -->|比對快照、合併來源| PROD
  PROD -->|規則檢查| REV
  REV -->|LLM 建議值| REV
  REV -->|人核准後寫回| PROD
  AF{{"Airflow<br/>每日排程"}} -.-> O
  AF -.-> L
  AF -.-> D
```

## 元件

| 元件 | 做什麼 | 技術 | 為什麼選它 | 狀態 |
|---|---|---|---|---|
| 抓 ① 開放資料（`src/petfood/open_data.py`） | 用 `$top`／`$skip` 分頁抓完整快照，每頁原樣存檔，附抓取紀錄 | Python、httpx | 開放資料沒有更新時間，只能整份抓再比對；一次只要 11 個請求。先寫進 `日期.partial/`，抓完才改名，所以沒有 `.partial` 的資料夾一定是完整的 | 完成（slice 1） |
| 快照檔案（`data/raw/open/<日期>/`） | 11 個 `page-NN.json`、`fetch_log.jsonl`、`manifest.json` | 檔案系統 | 原樣保存，之後的步驟都能從原始位元組重跑；PostgreSQL 的 raw 層在 slice 2 從這裡載入 | 完成（slice 1） |
| 快照報告（`src/petfood/profile.py`） | 總筆數、重複編號、逐欄空白數、跟另一份快照比對新增／消失／改變 | Python 標準函式庫 | 每次抓完先確認資料長得跟預期一樣，欄位變了或筆數掉了會馬上看到 | 完成（slice 1） |
| 抓 ② 申報網列表 | 每天照更新時間抓最新的幾頁 | Python、httpx | 只有它有上架狀態和更新時間，而且不夾照片 | 規劃中 |
| 抓 ③ 申報網詳細 | 背景補英文品名、製造廠、照片 | Python、httpx | 這三樣只有詳細頁有；每筆夾照片，所以限速、可續抓 | 規劃中 |
| raw 層 | 原樣保存每次抓到的資料 | PostgreSQL JSONB | 規則改了可以從原始資料重算；JSONB 不用事先定欄位 | 規劃中 |
| 商品表 | 一個食品編號一筆目前的版本，留歷史 | PostgreSQL、SCD Type 2 | 每日快照比對產生變動，看得到商品何時改了什麼 | 規劃中 |
| 規則檢查 | 找缺漏、矛盾、格式錯誤 | Python | 有標準答案的問題用規則判斷，結果可重現 | 規劃中 |
| LLM 補值 | 對規則抓到的問題提出建議值和理由 | LangGraph | 寫回前要停下來等人核准，LangGraph 的 interrupt 就是做這件事 | 規劃中 |
| 排程 | 每天依序跑抓取、載入、檢查 | Airflow 3 | 延續 airflow-etl 的經驗；看得到每天跑的紀錄，失敗會重試 | 規劃中 |
| 照片 | 解碼後存成檔案 | 檔案系統 | 約 26 GB，放資料庫太重；資料庫只記路徑和 hash | 規劃中 |

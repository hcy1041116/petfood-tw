# petfood-tw

台灣市售寵物食品的資料管線：每天從農業部的開放資料和寵物食品申報網收集約 10 萬筆商品資料，用規則找出缺漏和矛盾，由 LLM 提出建議值，人核准後才寫回。

> 開發中。架構見 [docs/architecture.md](docs/architecture.md)，資料來源的決定見 [docs/adr/0001-data-sources.md](docs/adr/0001-data-sources.md)。

## 目前的實測結果

- **營養成分解析**：用申報網拆好的表格當標準答案。表格攤平成文字的 312 筆商品、1,866 個數值全對（2026-12-15）；標準答案擴大到 13,681 筆後整體 54%，落差主要來自沒寫基準的自由文字，是下一步要補的。
- **自然語言搜尋的條件解析**：30 句標準問句，逐欄位比對 30/30；結果用另一份程式重查，600 筆 0 筆違反條件（2026-12-17）。
- **檢索評估**：37 題、7 種做法、3,021 對標註。nDCG@10：一般的混合 RAG（向量＋BM25）0.350，先用 SQL 篩條件再排序 0.774，差距經 Holm 校正後 p＝0.0001；排除式問句（「不要魚」）差距最大，0.146 對 0.878。分數來自 LLM 評分員，人工校準進行中，數字為暫定（設計見 [ADR 0004](docs/adr/0004-retrieval-eval-design.md)）。

## 資料來源

- 農業部「寵物食品資料」開放資料（[data.gov.tw 93696](https://data.gov.tw/dataset/93696)），政府資料開放授權條款第 1 版
- 農業部寵物食品申報網（[petfood.moa.gov.tw](https://petfood.moa.gov.tw/Web/Food)）

個人申報者的姓名不會出現在本專案的任何公開輸出。

## 開發

需要 Python 3.12、[uv](https://docs.astral.sh/uv/)。

```bash
uv sync
uv run pytest
uv run ruff check .
```

## 使用

```bash
# 抓一份 ① 開放資料完整快照，存到 data/raw/open/<今天日期>/
uv run petfood fetch-open

# 起資料庫、建表、把所有快照依日期載入（每個商品保留歷史版本）
docker compose up -d db
uv run petfood load-open

# 申報網列表：第一次完整抓取（約 50 分鐘），之後增量；載入；兩個來源對照
uv run petfood fetch-list
uv run petfood fetch-list --incremental
uv run petfood load-list
uv run petfood report-coverage

# 申報網詳細頁：補英文品名、製造廠、照片（只在平日 19:00～08:00 和週末跑）
uv run petfood fetch-detail --limit 100

# 營養成分解析、和申報網表格比對正確率、跑規則產生待審清單
uv run petfood parse-nutrition
uv run petfood eval-nutrition
uv run petfood check-rules

# LLM 對 R2/R3 提出建議（會花錢，先跑 5 筆）、人在終端機審核，核准才寫回
uv run petfood suggest --limit 5 --rule R2
uv run petfood review
uv run petfood review-summary

# 本機網頁原型：搜尋、商品頁三層（申報原文／自動整理／人工確認）、用一句話找，開 http://127.0.0.1:8000
uv run petfood serve

# 自然語言搜尋：一句話 → 條件 → 商品 → 附原文引用的說明（會呼叫 LLM）
uv run petfood ask "貓乾糧 不要魚底"
uv run petfood eval-search --limit 5
# 模糊需求用的向量（付費，先跑 5 筆看費用；資料庫要用 docker/db.Dockerfile 的映像檔）
uv run petfood embed --limit 5

# 檢索評估：7 種做法（向量、BM25、混合、條件篩選、reranker…）在 37 題上比 nDCG@10
# 設計見 docs/adr/0004-retrieval-eval-design.md
uv run petfood eval-retrieval-run --limit 5             # 每種做法取前 20 筆（會呼叫付費 API，先跑 5 題）
uv run petfood eval-retrieval-judge --limit 5            # 規則先判，再交給 LLM 評分員（預設用 claude -p）
uv run petfood eval-retrieval-sample                     # 抽人工盲標的組合，到 /label 標
uv run petfood eval-retrieval-report                     # 指標、排列檢定、評分員和人工的一致度

# 每日排程：起 Airflow（UI 在 http://127.0.0.1:8081），petfood_daily 每天 06:17 跑
docker compose --profile airflow up -d --build

# 產生快照報告（總筆數、逐欄空白數），可以跟另一份快照比對
uv run petfood report-open data/raw/open/<日期> --compare data/raw/open/<另一個日期>
```

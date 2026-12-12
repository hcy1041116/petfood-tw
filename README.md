# petfood-tw

台灣市售寵物食品的資料管線：每天從農業部的開放資料和寵物食品申報網收集約 10 萬筆商品資料，用規則找出缺漏和矛盾，由 LLM 提出建議值，人核准後才寫回。

> 開發中。架構見 [docs/architecture.md](docs/architecture.md)，資料來源的決定見 [docs/adr/0001-data-sources.md](docs/adr/0001-data-sources.md)。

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

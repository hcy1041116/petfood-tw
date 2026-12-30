# 檢索評估調查：中文 BM25、reranker、測試集、LLM 標註、回答評估、tracing

- **目的**：第 10 個 slice 要第一次量「檢索排序」的品質：約 40 題、分級相關性（0/1/2）、多系統合併前 20 筆建標註池、LLM 先標全部、人工標約 150 對量一致性，再比較五個系統（A 只用向量、B 只用 BM25、C 向量＋BM25 用 RRF、D 現在的做法 SQL 條件＋向量、E 是 D 加 reranker）。開始前先查清楚：中文 BM25 用什麼做、reranker 選哪個、測試集怎麼建才不偏、LLM 標註能信多少、要用什麼統計。之後的 slice 會做回答評估和 tracing，這裡先簡查。
- **日期**：2026-12-23。調查與撰寫時間 00:34–00:57（CST）。所有來源的存取日期都是 2026-12-23。
- **範圍**：(1) 繁體中文的關鍵字檢索：Python 的斷詞（jieba、ckip-transformers、字元二元組）和 BM25 函式庫（rank_bm25、bm25s）；PostgreSQL 擴充套件（pg_bigm、zhparser、pg_jieba、ParadeDB pg_search、VectorChord-bm25／pg_tokenizer，另外找到 pg_textsearch）。(2) 支援中文的 reranker。(3) 測試集：標註池、分級相關性、指標、沒標過的文件、題數、顯著性檢定。(4) LLM 標註跟人工標註的一致性和偏差。(5) 回答評估（簡查）。(6) tracing（簡查）。不重查 2026-12-17 調查（以下稱「前次調查」，`docs/research/2026-12-17-nl-search.md`）已經寫過的：RRF（k = 60）、BEIR、NevIR、ExcluIR、向量模型的數字弱點、RAGAS faithfulness 和 context precision、pgvector 索引、向量化模型選擇、PG 內建全文檢索和 pg_trgm 不會切中文。引用前次調查的來源寫成「前次 [S46]」。
- **方法**：
  - 讀原文：GitHub 上的 README、原始碼、LICENSE 用 curl 抓原始檔讀；版本和最後更新時間用 GitHub API、PyPI JSON API；PGDG 套件用 `Packages.gz` 套件索引；模型參數量和授權用 Hugging Face 模型 API；論文讀 arXiv HTML 或 PDF（用暫時環境的 pypdf 抽字，沒有裝進專案 venv）；ParadeDB 文件讀它的 `.md` 原始頁。
  - 第 2～6 題用同樣的規則、同樣的驗證等級分開查，最後合併、抽查。
  - 本專案實測（[S22]）：這台電腦的 `nproc`、`free -h`、`nvidia-smi`；對 `petfood-db-1` 跑唯讀 SQL（`SET default_transaction_read_only = on`）數常見詞在品名和原料裡出現幾筆；抽 3,000 筆商品文字（只放在暫存目錄、不 commit）比較 jieba 預設詞典、jieba 繁體詞典 `dict.txt.big`、字元二元組的切法和速度（jieba 用 `uv run --no-project --with jieba` 的暫時環境，沒有裝進專案 venv）；用 numpy 模擬 150 對標註時 kappa 的信賴區間；列舉 5 個系統時 Kendall τ 可能的值。
  - 沒有呼叫任何付費 API，沒有下載模型權重（只用 HTTP 標頭看檔案大小）。
- **驗證等級**：
  - **讀過原文**：讀到頁面本身、原始檔或 PDF 抽出的文字。WebFetch 會先經過一個小模型整理，凡是它回傳逐字引文的，算讀過原文。
  - **只看到摘要**：只看到搜尋引擎的摘要，或只讀了論文摘要沒讀內文。
  - **推論**：我根據上述資料推出來的，不是任何來源直接說的。

## 結論摘要

1. **系統 B（BM25）用 Python 的 bm25s，斷詞用「字元二元組」（相鄰兩個中文字一組），不要動資料庫**：bm25s 是 MIT、還在維護（2026-11 有新版），README 說比最常用的 rank_bm25 快幾個數量級[S6][S8]；rank_bm25 從 2022 年就沒發新版[S10]。Lucene 的 CJKAnalyzer 就是把中日韓文字切成二元組[S20]，研究用的 Lucene 檢索工具包 Anserini，中文（`zh`）也是對到它[S21]，所以二元組是有來源的標準 baseline。注意 bm25s 預設的切法 `\b\w\w+\b` 會把整串中文當成一個詞，一定要自己傳切詞函式[S7]。（選擇是推論）
2. **jieba 的繁體詞典缺很多寵物食品詞**：`dict.txt.big` 有 584,429 行、含繁體詞（雞肉、鮭魚、飼料、乾糧都有），但「鮪魚」「無穀」「化毛」「幼貓」「凍乾」「主食罐」都沒有；實測 jieba 把「鮪魚」切成「鮪／魚」、「無穀」切成「無／穀」[S2][S22]。這些詞在資料裡很常見（品名有「無穀」6,944 筆、「凍乾」7,503 筆）[S22]。用 jieba 就要自己補詞典，詞典的好壞又會變成另一個要解釋的變數；ckip-transformers 對繁體斷詞最準（README 寫 WS F1 97.60%，同一張表 jieba 只有 81.18%），但是 **GPL-3.0**，而且 README 沒有 CPU 速度數字[S3][S4]。
3. **PostgreSQL 這條路對 baseline 太重**：PGDG 的 trixie 套件庫裡沒有 pg_bigm、zhparser、pg_jieba、pg_search、VectorChord-bm25[S19]，全部要自己編譯或裝廠商的 .deb。pg_bigm 只加速 LIKE、算相似度，沒有 BM25 排序[S11]；pg_jieba 最後一次 commit 是 2022 年，README 只寫到 PG 11[S9][S13]；ParadeDB pg_search（AGPL-3.0）有 jieba、Lindera（CC-CEDICT）、chinese_compatible（一字一詞）三種中文斷詞，也有 PG17 trixie 的 .deb[S14][S15]；VectorChord-bm25 是 AGPLv3／ELv2 雙授權，有 PG17 的 .deb[S16]；pg_textsearch（PostgreSQL 授權，PGDG 有套件）本身不切中文，要搭 zhparser[S18][S19]。（「太重」是推論）
4. **reranker 先試 bge-reranker-v2-m3**：Apache-2.0、約 5.7 億參數、多語，fastembed 有 int8 ONNX 版（0.57 GB）可以不裝 PyTorch[S23][S32]。在 Qwen3 模型卡的中文重排測驗（CMTEB-R）上，bge-reranker-v2-m3 72.16，比 Qwen3-Reranker-0.6B 的 71.31 高[S27]。jina-reranker-v2 是 **CC BY-NC 4.0** 不能商用[S26]；mxbai v1 只有英文[S28]；Cohere 要付費[S34][S35]。**所有開源 reranker 都沒有公開 CPU 延遲數字**，要自己量。
5. **這台電腦其實有 GPU**：`nvidia-smi` 看得到 GeForce GTX 1660 SUPER 6 GB（driver 537.13、CUDA 12.2），CPU 是 i5-12400（6 核 12 緒）、記憶體 11 GiB（量的當下只剩約 3.8 GiB 可用）[S22]。這張卡是 Turing 架構，FlashAttention 2 要 Ampere 以上，所以只能跑 fp16 且不能用 flash-attn[S41]。（Turing 是推論）
6. **標註池：前 20 筆夠，E 要一起進池**：TREC DL 用前 10 筆建池，原文說這樣能確保所有 cutoff ≤ 10 的指標「對所有有參加建池的系統都精確」[S44]。我們取前 20、只報 @10 指標，A～D 的 @10 都會 100% 有標（推論）。E 如果只重排 D 的前 20 筆，它的前 10 筆一定已經在池裡；但如果重排 D 的前 50 或 100 筆，E 會把池外的商品拉進前 10，沒進池就會被低估，正是 Zobel 1998 量到的偏差（沒參加建池的系統平均被低估 0.5%～2.2%，答案多的題目可到 7%～19%）[S42]。每個系統都要報 Judged@10[S46]。
7. **統計：成對的 randomization（排列）檢定，配 Holm 校正**：Smucker 等人 2007 比了五種檢定，建議 randomization test，Wilcoxon 和 sign test「應該停用」[S52]；Urbano 等人 2019 的模擬說 t 檢定和排列檢定「表現幾乎一樣」，bootstrap-shift 偏向給太小的 p 值[S53]。40 題比 TREC 慣例的 50 題少，只抓得到中到大的差距[S50][S51][S52]。（題數判斷是推論）
8. **LLM 標註可以排出大致對的系統名次，但不能取代人**：UMBRELA（GPT-4o）跟 TREC 人工標註在四級的 κ 只有 0.31～0.37，但用它排系統，Kendall τ 有 0.87～0.94[S45]；TREC 2024 RAG 的大型研究也是 run 層級 τ 0.89～0.94，但「人比 UMBRELA 嚴格」[S57]。Clarke & Dietz 指出：自動標註排第 1 的系統人工只排第 5，故意迎合 LLM 標註的 run 自動排第 5、人工排第 28；LLM 標註「偏好 LLM 排序的系統」[S60]。對我們：E 如果用 LLM 重排，又用同一家 LLM 標註，就是循環評估[S59][S60]；LLM 容易被「含查詢字」騙成相關[S61]，這會偏向 B，對「不要魚」這種排除式查詢尤其危險。
9. **一致性用加權 κ，150 對大約 ±0.11**：0/1/2 是有順序的，用 quadratic 加權 Cohen's κ 當主要數字，另外報不加權 κ 和二元 κ（≥2 才算相關）方便跟文獻比，並附混淆矩陣（推論）。模擬：150 對時 quadratic κ 的 95% 範圍約 ±0.11，能分辨 0.4 和 0.7、分不出 0.6 和 0.7[S22]；150 對分散在 40 題裡不是獨立樣本，信賴區間要用「以題目為單位」的 bootstrap（推論）。5 個系統的 Kendall τ 只有 11 種可能值，相鄰兩名對調一次就從 1.0 掉到 0.8，所以文獻常用的「τ ≥ 0.9」在我們這裡等於「名次完全一樣」[S22][S66]。
10. **回答評估和 tracing 的方向**：RAGAS 現在是 0.4.4，Context Recall／Precision 都有「比 ID」的版本，不用 LLM[S67][S69]；LLM 當評審有位置、冗長、偏好自己的偏差[S74]。OpenTelemetry 的 GenAI 規範已經搬到獨立 repo，v0.1.0（2026-11-21），全部還在 Development[S75]；`gen_ai.usage.input_tokens`／`output_tokens` 這些名字可以直接當本機 PostgreSQL trace 表的欄位名，再加一個規範版本欄位（推論）。Langfuse 自架要 PostgreSQL、ClickHouse、Redis、S3 四個服務[S78]，對作品集太重；Phoenix 一個 pip 套件就能跑，但授權是 Elastic License 2.0[S81]。

## 1. 中文關鍵字檢索（BM25）

### 1.1 斷詞方式

| 方式 | 授權／維護 | 繁體中文 | 速度 | 來源 |
|---|---|---|---|---|
| jieba（Python） | MIT；PyPI 最新 0.42.1 是 2020-01-20，GitHub 最後一次 commit 2020-02-15，repo 沒封存 | README 寫「支持繁体分词」，另外提供「支持繁体分词更好的词典文件」`dict.txt.big`，用 `jieba.set_dictionary()` 換掉；`dict.txt.big` 8,583,143 bytes、584,429 行 | README：「1.5 MB / Second in Full Mode」「400 KB / Second in Default Mode」（i7-2600）；4 核平行版 1 MB/s | [S1][S2][S9][S10] 讀過原文 |
| jieba 搜尋模式 | 同上 | `cut_for_search` 在精確模式上再把長詞切短，README 說「適合用於搜尋引擎建立倒排索引」 | — | [S1] 讀過原文 |
| ckip-transformers（中研院 CKIP） | **GPL-3.0**（程式和 Hugging Face 上的斷詞模型都是）；最新 0.3.4（2023-04-09），之後沒有新 commit | 專門做繁體：模型訓練於 ZhWiki、CNA，斷詞訓練於 ASBC；README 的繁體測試集 WS F1：BERT Base 97.60%（1.02 億參數）、ALBERT Tiny 96.66%（400 萬參數）；同一張表「Jeiba」81.18% | README 沒有 CPU 速度數字；`device=-1` 是 CPU（預設），可以設 `batch_size`、`max_length` | [S3][S4][S9][S10] 讀過原文；jieba 81.18% 用的是哪個詞典 README 沒寫 |
| 字元二元組（相鄰兩字一組） | 自己寫，十幾行 | 不需要詞典，繁簡都一樣 | 實測同一批 3,000 筆 0.046 秒[S22] | Lucene CJKAnalyzer：「forms bigrams of CJK with CJKBigramFilter」[S20]；Anserini 的 `AnalyzerMap` 把 `"zh"` 對到 `CJKAnalyzer`[S21]，讀過原文 |
| 單字（一字一詞） | — | 同上 | — | ParadeDB 的 `chinese_compatible` 就是「treats each CJK character as its own token」[S14] 讀過原文 |

**實測（[S22]）**：抽 3,000 筆商品（品名＋原料前 300 字，共 253,975 字），比較三種切法。

| 句子 | jieba 預設詞典（搜尋模式） | jieba `dict.txt.big`（搜尋模式） | 字元二元組 |
|---|---|---|---|
| 汪喵星球 無穀主食罐 鮪魚雞肉 幼貓 化毛配方 | 汪／喵／星球／無／穀／主食／罐／鮪／**魚雞肉**／幼貓／化毛／配方 | 汪／喵／星球／無／穀／主食／罐／鮪／魚／雞肉／幼貓／化毛／配方 | 汪喵／喵星／星球／無穀／穀主／主食／食罐／鮪魚／魚雞／雞肉／幼貓／化毛／毛配／配方 |
| 皇家 腎臟保健 低磷 乾糧 貓用 | 皇家／腎臟／保健／低／磷／乾糧／貓用 | 同左 | 皇家／腎臟／臟保／保健／低磷／乾糧／貓用 |
| 凍乾鮭魚 挑嘴貓適口性佳 | 凍乾／鮭魚／挑嘴／**貓適口**／性佳 | 凍乾／鮭魚／挑嘴／貓／適口／性佳 | 凍乾／乾鮭／鮭魚／挑嘴／嘴貓／貓適／適口／口性／性佳 |
| 速度（3,000 筆） | 0.59 秒（初始化後） | 0.44 秒 | 0.046 秒 |

- jieba 兩個詞典都把「鮪魚」切成「鮪」「魚」、「無穀」切成「無」「穀」。`dict.txt.big` 裡查不到這些詞：鮪魚、無穀、化毛、幼貓、雞肉粉、主食罐、凍乾、葡萄糖胺、蔓越莓；查得到：雞肉、鮭魚、飼料、罐頭、腎臟、乾糧、魚油、鱈魚、火雞、牛磺酸、卵磷脂、益生菌[S2][S22]。（「幼貓」「化毛」「凍乾」不在詞典裡卻被切對了，是 jieba 的 HMM 猜新詞[S1]，不保證每次都對；這是推論）
- 二元組會產生「穀主」「乾鮭」「嘴貓」這種沒意義的組合，但 BM25 的 IDF 會讓它們的權重自動變低（推論）。查詢也用同樣的切法，「鮪魚」「無穀」「低磷」都會變成同一個詞，比 jieba 穩定（推論）。
- jieba 0.42.1 在 Python 3.13 會印 `SyntaxWarning: invalid escape sequence`（還能跑）[S22]。
- 全部 104,767 筆（2026-12-23 量的筆數，前次是 104,745）每筆約 90 字，jieba 約 15～20 秒、二元組約 2 秒（推論，用上面的速度換算）。

**資料裡的詞頻（[S22]，唯讀 SQL，`core.product_public`）**：

| 詞 | 品名含這個詞 | 原料含這個詞 |
|---|---|---|
| 魚 | 23,618 | 43,048 |
| 雞肉 | 23,265 | 36,370 |
| 鮪魚 | 7,951 | 10,650 |
| 凍乾 | 7,503 | 1,407 |
| 無穀 | 6,944 | 8 |
| 鮭魚 | 5,419 | 12,794 |
| 主食罐 | 2,931 | 7 |
| 化毛 | 1,179 | 19 |
| 幼貓 | 971 | 2 |
| 泌尿 | 969 | 123 |
| 挑嘴 | 721 | 0 |
| 腎 | 669 | 1,170 |
| 低磷 | 120 | 7 |
| 適口 | 30 | 10 |
| 鳕（簡體）／鸡（簡體） | 2／0 | 4／0 |

對我們的意義（推論）：「挑嘴」只在品名出現（721 筆），「適口」幾乎沒有，所以「適合挑嘴的」這種模糊需求，BM25 只能靠品名裡剛好有「挑嘴」兩個字。資料幾乎全是繁體，不需要繁簡轉換。

### 1.2 Python 的 BM25 函式庫

| 函式庫 | 授權／維護 | 重點 | 來源 |
|---|---|---|---|
| rank_bm25 | Apache-2.0；PyPI 最新 0.2.2（2022-02-16），最後一次 commit 2024-10（改 README） | 有 Okapi BM25、BM25L、BM25+；「不做任何前處理」，要自己給切好的詞；作者自己在 README 建議大規模用途改用 retriv | [S5][S9][S10] 讀過原文 |
| bm25s | MIT；PyPI 最新 0.3.17，GitHub 最後一次 commit 2026-12-02 | 只靠 numpy 和稀疏矩陣，建索引時先把每個詞的分數算好；論文摘要：「up to a 500x speedup compared to the most popular Python-based framework」；可選 numba 加速、mmap 讀索引；BM25 變體有 robertson、atire、bm25l、bm25+、lucene（預設 `method="lucene"`）；可以存檔、載入 | [S6][S8][S9][S10] 讀過原文（論文只讀摘要） |
| bm25s 的預設切詞 | — | `Tokenizer` 預設 `splitter=r"(?u)\b\w\w+\b"`；中文字都算 `\w`，中間又沒有空白，所以一整串中文會變成一個詞。可以傳自訂函式或正規式 | [S7] 讀過原文（原始碼）；「整串變一個詞」是推論 |

### 1.3 PostgreSQL 擴充套件

| 擴充套件 | 做什麼 | 授權 | PG17 | Debian trixie／PGDG | 維護 | 來源 |
|---|---|---|---|---|---|---|
| pg_bigm | 二元組 GIN 索引，加速 LIKE／ILIKE；`bigm_similarity` 算相似度。**沒有 BM25 排序** | PostgreSQL License | 1.2 的文件列出測過 9.1～19 | PGDG trixie 沒有套件；要從原始碼編譯 | 最新 v1.2-20261118（2026-11-17） | [S11][S19][S9] 讀過原文 |
| zhparser | 用 SCWS 斷中文的 PG 全文檢索 parser（`to_tsvector` 能切中文）；排序用 PG 的 `ts_rank`，不是 BM25 | 類 BSD（COPYRIGHT 檔） | 2.4（2026-06-06）的 CI 跑 PG 16／17／18 | PGDG trixie 沒有；要先編譯 SCWS 再編譯 zhparser；Docker Hub 官方映像只有 PG 15／16、bookworm／bullseye，最後更新 2024-01 | 2026-11 還有 commit | [S12][S19] 讀過原文 |
| zhparser 的繁體 | README：「zhparser默认的词典是简体中文，如果需要繁体中文」要另外到 SCWS 網站下載 XDB 詞典 | — | — | — | — | [S12] 讀過原文 |
| pg_jieba | cppjieba 做的 PG 全文檢索 parser | BSD-3-Clause | README 的徽章和測試只到 PG 11 | PGDG trixie 沒有 | 最後一次 commit 2022-11-22 | [S13][S9][S19] 讀過原文；PG17 能不能編譯沒試 |
| ParadeDB pg_search | 在 PG 裡做 BM25（Tantivy）。中文斷詞三種：`chinese_compatible`（一字一詞）、`lindera(chinese)`（CC-CEDICT 詞典）、`jieba`（文件說最能切對有歧義的詞但較慢，預設開 `search_mode`）；jieba 和 chinese_compatible 都可以加 `chinese_convert=t2s` 先轉成簡體 | AGPL-3.0；Community 版自架單機免費 | 有 | 官方 GitHub release 有 `postgresql-17-pg-search_0.28.3-1PARADEDB-trixie_amd64.deb`（2026-12-20）；PGDG 沒有 | 非常活躍（2026-12-22 還有 push） | [S14][S15][S19] 讀過原文 |
| VectorChord-bm25 ＋ pg_tokenizer | BM25（Block-WeakAnd）索引；斷詞交給 pg_tokenizer。中文要用 jieba 前處理器，再用資料訓練自訂詞表 | VectorChord-bm25：AGPLv3／ELv2 雙授權；pg_tokenizer：Apache-2.0 | 有 | GitHub release 0.3.0（2025-12-15）有 `postgresql-17-vchord-bm25_0.3.0-1_amd64.deb`；PGDG 沒有；官方建議用 `tensorchord/vchord-suite` 映像檔 | repo 已搬到 `supervc-stack`；vchord-bm25 最後 push 2026-08，pg_tokenizer 2025-09 | [S16][S17][S9][S19] 讀過原文 |
| pg_textsearch（Timescale） | BM25 索引，`ORDER BY content <@> '查詢'`；斷詞用 PG 的 text search configuration。README 的中文範例要先裝 zhparser | PostgreSQL License | 支援 17、18、19 | **PGDG trixie 有** `postgresql-17-pg-textsearch` 1.6.1 | 2026-12-22 還有 commit | [S18][S19] 讀過原文 |

對我們的意義（推論）：

- PGDG 上唯一有的 pg_textsearch 自己不會切中文；能直接切中文又有 BM25 的（pg_search、VectorChord-bm25）都要換映像檔或裝廠商的 .deb，而且是 AGPL。為了一個「拿來比較的 baseline」改資料庫，不划算；它也會把「斷詞好壞」和「資料庫怎麼算 BM25」混在一起。
- 如果之後 BM25 要變成正式功能（例如混合搜尋上線），再比較 pg_search（jieba 或 chinese_compatible）和 pg_textsearch＋zhparser。到時候也要注意 pg_search 的 jieba 用的是簡體詞典，`chinese_convert=t2s` 先轉簡體可能比較好，但文件沒有寫它用哪個詞典（推論）。

### 1.4 建議

- **用 bm25s，切法用「中文字元二元組＋英數字整串」**，索引的文字跟向量化的文字一樣（`embeddings.text_for`：品名｜種類｜適用｜原料前 300 字），兩個系統才比得公平。
- jieba＋自己補的詞典當成「可選的第二種 B」，只有在二元組的 B 明顯比 A 差、想知道是不是斷詞害的時候才做。
- 理由：二元組是 Lucene／Anserini 的中文預設[S20][S21]，不需要詞典，切法可以用一句話解釋；bm25s 的授權、維護、速度都比 rank_bm25 好[S6][S8][S10]；全部在 Python，不動資料庫。（推論）

## 2. 重新排序模型（reranker）

### 2.1 這台電腦

| 項目 | 實測 |
|---|---|
| CPU | 12th Gen Intel Core i5-12400，6 核 12 緒（`nproc` = 12） |
| 記憶體 | 11 GiB，swap 4 GiB；量的當下已用 7.9 GiB、可用約 3.8 GiB（同時跑著 Airflow、其他專案的容器） |
| GPU | `nvidia-smi`：NVIDIA GeForce GTX 1660 SUPER，6,144 MiB，已用 1,051 MiB，driver 537.13，CUDA 12.2 |
| 系統 | WSL2（Linux 6.6.87.2-microsoft-standard-WSL2），Ubuntu 24.04.4 |
| 專案 venv | 沒有 torch、onnxruntime、fastembed、numpy（`pyproject.toml` 也沒有） |

來源：[S22] 實測。

- 原本以為只有 CPU，但 WSL2 裡看得到這張卡。GTX 1660 SUPER 是 Turing 架構；FlashAttention 2 README 寫只支援 Ampere 以後的卡（Turing 要另外用 flash-attention-turing），bf16 也要 Ampere 以上[S41]。所以這張卡能用 fp16，不能用 flash-attn（Turing 是推論）。
- PyTorch 在這個 WSL2 能不能真的用 CUDA，沒有測（調查時不往專案 venv 裝東西）。
- 前次調查實測：fastembed（ONNX、12 緒）跑 1.18 億參數的 MiniLM 向量化每秒約 40 筆，jina-v2-base-zh 10 分鐘跑不完 1,000 筆（前次 §8）。reranker 是 cross-encoder，每對（問句＋商品）都要跑一次模型，CPU 會更吃力（推論）。

### 2.2 比較表

| 模型 | 授權（能否商用） | 參數量 | 最長輸入 | 語言 | ONNX／CPU | 公開的延遲 | 來源 |
|---|---|---|---|---|---|---|---|
| BAAI/bge-reranker-v2-m3 | Apache-2.0，可以 | 567,755,777 | config 8,194；模型卡範例 `max_length=512` | 卡片寫 multilingual，中英文也推薦用它；沒分繁簡 | 原 repo 沒有 onnx；fastembed v0.10.0 支援一般版（2.27 GB）和 **int8 版（0.57 GB）**；onnx-community 有 fp16、int8、q4 | 沒有 | [S23][S32][S33] 讀過原文 |
| BAAI/bge-reranker-base | MIT，可以 | 278,044,931 | 512 | 中文、英文 | repo 有 onnx；fastembed 支援（1.04 GB） | 沒有 | [S24][S32] 讀過原文 |
| BAAI/bge-reranker-large | MIT，可以 | 559,891,971 | 512（推論，同架構） | 中文、英文 | repo 有 onnx；fastembed 沒列 | 沒有 | [S25][S32] 讀過原文 |
| jinaai/jina-reranker-v2-base-multilingual | **CC BY-NC 4.0，不能商用**；卡片說商用要走 Jina API、AWS 或 Azure | 278,437,633 | 1,024 tokens，更長的用滑動視窗 | multilingual，沒逐一列 | repo 有 onnx（含 int8、q4）；fastembed 支援（1.11 GB）；預設用 flash-attn，可以關 | 只寫 flash-attn「快 3～6 倍」，沒有秒數 | [S26][S32] 讀過原文 |
| Qwen/Qwen3-Reranker-0.6B | Apache-2.0，可以 | 595,776,512 | 32K；範例用 8,192 | 100 種以上；建議指令用英文寫 | 官方沒有 ONNX（只有品質未驗證的社群版）；是 LLM 架構，看模型回 yes／no 打分；sentence-transformers 的 CrossEncoder 可以載入，transformers ≥ 4.51 | 沒有 | [S27] 讀過原文 |
| mixedbread mxbai-rerank xsmall／base／large-v1 | Apache-2.0 | 約 7,083 萬／1.84 億／4.35 億 | 512 | **只有英文** | 有 onnx 和量化版 | 沒有 | [S28] 讀過原文 |
| mixedbread mxbai-rerank base／large-v2 | Apache-2.0 | 約 4.94 億／15.44 億 | config 32,768 | 100 種以上，卡片說英文和中文特別好 | 沒有 onnx；LLM 架構 | **A100 GPU** 上 base 0.67 秒、large 0.89 秒，沒寫一次排幾篇 | [S29] 讀過原文 |
| FlashRank 的 ms-marco-MultiBERT-L-12 | 函式庫 Apache-2.0；模型檔所在的 repo 是 **CC BY-SA 4.0** | 卡片沒寫；壓縮檔 103 MB，約 1.1 億參數（推論） | 自己設 `max_length` | 100 種以上；mBERT 的語言清單有「Chinese (Traditional)」；README 說英文不要用它 | 只用 ONNX，不需要 torch | 只寫「Super-fast」 | [S30][S31] 讀過原文 |
| Cohere Rerank（付費） | 付費 API；trial key「不得用於 production 或商業用途」 | 不公開 | v5.0、v4.0 的 pro／fast 32K；v3.5 4K | Rerank 5 寫 100 種以上，特別列出中文 | 只有雲端 | 沒有 | [S34][S35][S36][S37] 讀過原文 |
| LLM 列表式重排（RankGPT） | 程式 Apache-2.0；成本看用哪個 LLM | — | 滑動視窗：BM25 前 100 篇，視窗 20、每次移 10，從後往前排 | 測了 Mr. TyDi 10 種語言，**沒有中文** | 不適用 | 見 2.4 | [S39][S40] 讀過原文 |

### 2.3 中文的分數（各模型卡自己報的，不同表不能互比）

| 測驗 | 分數 | 來源 |
|---|---|---|
| C-MTEB Reranking 平均 | bge-reranker-base 65.42、large 66.09 | [S24] 讀過原文 |
| CMTEB-R（Qwen3 卡片；重排 Qwen3-Embedding-0.6B 找出的前 100 篇） | gte-multilingual-reranker-base 74.08、**bge-reranker-v2-m3 72.16**、Qwen3-Reranker-0.6B 71.31、jina-v2 63.37 | [S27] 讀過原文 |
| AirBench（中英文，jina 卡片） | jina-v2 61.33、bge-reranker-v2-m3 61.28 | [S26] 讀過原文 |
| mxbai v2 卡片的「Chinese」欄（沒寫資料集） | base-v2 83.70、large-v2 84.16、large-v1 72.53 | [S29] 讀過原文 |

沒有任何一個模型報**繁體**中文的分數。

### 2.4 RankGPT（Sun et al., EMNLP 2023）

- gpt-4 在 TREC 和 BEIR 的 nDCG@10 平均比 monoT5（30 億參數）高 2.7 和 2.3[S39]。
- 成本（TREC，每個 query）：gpt-3.5 約 2 萬 token、10 次請求、US$0.040；gpt-4 US$0.596；只讓 gpt-4 重排 gpt-3.5 排好的前 30 篇 US$0.098[S39]。
- 視窗 20 的 nDCG@10 最好；作者自己寫的缺點：延遲高、生成結果不穩定；LLM 漏掉的段落接在最後、維持原順序[S39]。
- 對我們（推論）：用 gpt-5.4-mini 的資料分享免費額度（前次 §3.2）做 E 的其中一種，花費可以是 0，但它跟 D 的條件抽取、跟 LLM 標註用同一家模型，會有第 4.2 節的循環問題。

### 2.5 Cohere 的計費和資料

- 計費單位是「1 個 query 加最多 100 篇文件」算一次搜尋；文件加 query 超過 500 tokens 會切段，每段算一篇[S35]。官方定價頁沒有寫單價[S35]；第三方寫 v3.5 每 1,000 次 US$2.00（只看到摘要）[S38]。
- 速率：trial 每分鐘 10 次、每月 1,000 次；正式金鑰每分鐘 1,000 次[S36]。
- 資料：送去的內容可能被拿去訓練，可以在設定裡關掉，但只對關掉之後的資料有效；紀錄 30 天後刪除[S37]。

### 2.6 CPU 延遲（推論，沒有任何官方數字）

依前次實測（1.18 億參數每秒約 40 筆）和參數量粗估：重排 D 的前 20 筆，2.8 億參數的模型約 1～2 秒，約 6 億參數的模型（bge-reranker-v2-m3、Qwen3-0.6B）約 3～6 秒；int8 ONNX 可能再快 2～3 倍；GPU fp16 應該在 1 秒內。這些都要在第 10 個 slice 實測，並跟 RRF、向量搜尋的延遲一起報 p50／p95。

## 3. 建測試集

### 3.1 標註池和偏差

| 主題 | 內容 | 來源 |
|---|---|---|
| TREC 的標註池可靠嗎 | Zobel 1998：系統之間的相對名次大致可靠，但 recall 被高估，估計「頂多找到 50%～70% 的相關文件」。把某個系統獨有的文件從標註池拿掉再算：TREC-5 池深 100 時平均只差 0.5%、最多 3.5%，答案最多的 10 題平均 7%；TREC-3 整體 2.2%、那 10 題 19%。池深 10 時 TREC-5 2.3%、TREC-3 14%。原文：「use of adequate pool depth is essential」；沒參加建池的新系統，分數「probably being underestimated」 | [S42] 讀過原文（PDF 抽字） |
| 標註池太小的偏差 | Buckley 等人 2007：標註池相對整個文件集太小時，相關文件會偏向「含題目標題字詞」的文件（AQUAINT／TREC 2005） | [S43] 讀過原文（摘要＋前言） |
| TREC DL 的做法 | 2019 年：所有 run 的前 10 筆合成標註池，再用 HiCAL 主動挑文件補標。原文：「top-10 pools … ensure that all measures based on document-level cutoffs less than or equal to ten are precise for all judged runs」；另外做「拿掉一隊重建標註池」的重用性測試，看 Kendall τ 和最大名次掉落 | [S44] 讀過原文（PDF 抽字） |
| Judged@k | 前 k 筆有標註的比例（ir_measures：「Percentage of results in the top k … that have relevance judgments」） | [S46] 讀過原文 |

套到我們（推論）：

- 5 個系統 × 40 題 × 前 20 筆，最多 4,000 對；系統之間會重疊，去重後大約 2,000～3,000 對。A、B、C 不套 SQL 條件，前 20 筆裡應該有很多違反條件的商品。
- **E 要不要進池**：E 如果只重排 D 的前 20 筆，E 的前 10 筆是 D 前 20 筆的子集合，一定在池裡，進不進池都一樣。如果 E 重排的是 D 的前 50 或 100 筆，E 可能把 D 排在 21 名以後、沒人標過的商品拉進前 10，這時 E 不進池就會被低估（Zobel 的偏差）。最簡單的做法：E 也取前 20 進池，每個系統都報 Judged@10。
- Buckley 2007 的「含查詢字」偏差，對我們的意思是：如果只有 B 進池，相關集合會偏向含查詢字的商品。五個做法不同的系統一起建池可以減輕這個問題。
- 可以照 Zobel 的做法做一次「留一個系統」檢查：把某個系統獨有的商品從標註池拿掉，看它的 nDCG@10 掉多少。

### 3.2 分級相關性的定義

- TREC DL 2019 段落任務用 4 級：0 Irrelevant、1 Related（主題相關但沒有回答）、2 Highly relevant、3 Perfectly relevant。原文：「only Highly and Perfectly Relevant were considered to be relevant for binary measures … though nDCG scores did use a gain value of 1 for the Related passages」。文件任務則是 1 以上都算相關[S44]。
- UMBRELA 把這四級的 NIST 原文定義直接放進 prompt；算二元 κ 時 0、1 合成不相關、2、3 合成相關[S45]。
- 我們的 0/1/2（推論）：
  - 2：符合問句的所有硬條件（物種、種類、要／不要的原料、營養素門檻），而且符合模糊需求。
  - 1：符合硬條件，但模糊需求看不出來符合（例如「挑嘴」在商品文字裡沒有依據）；或者只差一個不重要的部分。
  - 0：違反任何一個硬條件，或者主題不對。
  - Recall@10、MRR 用「≥ 2 才算相關」（對應 TREC DL 段落任務），另外報「≥ 1」的寬鬆版當敏感度分析；nDCG 用分級增益。
- 違反硬條件就是 0，這一部分可以用 30 題標準答案裡的 `expected` 條件和現有的規則檢查自動判，不必交給 LLM 或人；LLM 和人只需要判模糊需求（推論）。這樣也避開第 4.2 節「LLM 看到查詢字就判相關」對排除式查詢的風險。

### 3.3 指標定義

| 指標 | 定義 | 來源 |
|---|---|---|
| nDCG@k | ir_measures：「Uses graded labels」，引 Järvelin & Kekäläinen 2002；`gains` 可以自訂對照，`judged_only` 可以只算有標的。pytrec_eval 是 `dcg='log2'`（線性增益 rel／log2(i+1)），gdeval 是 `'exp-log2'`（(2^rel − 1)／log2(i+1)，ranx 叫「NDCG Burges」） | [S46][S47] 讀過原文 |
| 0/1/2 的兩種增益 | 線性：0／1／2。指數：0／1／3，比線性更重視 2 分（推論） | 推論 |
| Recall@k | ir_measures：「fraction of relevant documents … retrieved by rank k」，`rel` 是算相關的最低等級。文件另外提醒：有些任務把「前 k 筆有沒有任何相關」叫 Recall@k，TREC 叫 Success@k | [S46] 讀過原文 |
| MRR（RR） | 第一個相關結果的名次倒數；ir_measures 的 `rel` 預設 1，分級資料要自己設成 2 | [S46] 讀過原文 |
| 相對 recall | 分母只算標註池裡找到的相關商品，所以是相對值，會被高估 | [S42] 讀過原文；套到我們是推論 |

### 3.4 沒標過的文件

- **bpref**（Buckley & Voorhees 2004）：只用「有標成不相關」的文件來算，沒標的不算；原文說相關文件很少（一兩篇）時「excessively coarse」，所以另外提出 bpref-10[S48]。
- **condensed list**（Sakai 2007）：先把沒標的文件從排序拿掉，再算 nDCG′、AP′；後續研究說這些比 bpref 穩健（只看到摘要）[S49]。ir_measures 的 `judged_only` 就是這個做法[S46]。
- 對我們（推論）：5 個系統都進池、只報 @10，Judged@10 會是 100%，bpref 和 condensed list 是給「之後新加的系統」用的保險。新系統加進來時先看 Judged@10，低於 100% 就補標，或至少同時報 condensed 版的 nDCG′。

### 3.5 需要多少題

- Voorhees & Buckley 2002：題數少時錯誤率比預期大（讀過 NIST 頁面上的摘要）[S50]。
- Sakai 2016〈Topic set size design〉：傳統測試集「typically have n=50–100 topics」但很難說為什麼；他用 paired t、ANOVA、信賴區間三種方式算需要的題數，要先有 topic × run 分數矩陣估變異數；不同指標需要的題數差很多（只讀到摘要）[S51]。
- Smucker 2007：「N = 50 is a large sample. At smaller sample sizes, violations of normality may result in errors in the t-test」[S52]。
- Urbano 2019：模擬 25、50、100 題；t 檢定和排列檢定在各種題數下都把 Type I 錯誤守在 α；P@10、RR 或題數少時，方向判反（Type III）「can be as high as 2%」[S53]。
- 對我們（推論）：40 題比慣例少，只能偵測中到大的差距。40 題的分數出來後，可以用 Sakai 的方法回推「要偵測多大的差距需要幾題」，寫進結果。現在 30 題條件抽取的題目可以沿用，再補約 10 題「模糊需求」比較重的題目（例如挑嘴、軟一點、小顆粒），因為條件能完全決定的題目，D 和 E 幾乎不會有差別。

### 3.6 顯著性檢定

| 來源 | 結論 | 等級 |
|---|---|---|
| Smucker, Allan, Carterette 2007（CIKM） | randomization、bootstrap、t 檢定「largely agree」；Wilcoxon 和 sign 檢定「should be discontinued」；「we recommend the randomization test as the preferred test in all cases for which it is applicable」 | [S52] 讀過原文 |
| Urbano, Lima, Hanjalic 2019（SIGIR） | t 檢定和排列檢定「behave almost identically」，t 檢定比較簡單，是他們的首選；bootstrap-shift「systematic bias towards small p-values」；Wilcoxon、sign 建議停用 | [S53] 讀過原文 |
| Carterette 2012（TOIS，多重比較） | 沒讀到（PDF 主機逾時、沒有摘要） | [S54] 沒讀到 |
| ranx `compare` | `stat_test` 可以是 `"fisher"`（Fisher randomization）、`"student"`（paired t）、`"Tukey"`（Tukey HSD）；`n_permutations` 預設 1000、`max_p` 預設 0.01。文件對預設是哪一個檢定前後寫法矛盾；沒提 Bonferroni 或 Holm | [S55] 讀過原文 |

對我們（推論）：用題目層級配對的 randomization（排列）檢定，排列 10 萬次以上；事先只定 4 個要比的組合（C vs A、C vs B、D vs C、E vs D），用 Holm 校正；t 檢定當對照。五個系統兩兩比是 10 對，全部比的話也用 Holm，或用 ranx 的 Tukey HSD。

## 4. LLM 標註和人工標註

### 4.1 主要研究

| 研究 | 做法 | 結果 | 來源 |
|---|---|---|---|
| Thomas, Spielman, Craswell, Mitra 2023（Bing） | TREC Robust 2004；prompt 元素有 role、description、narrative、aspects、多位評審 | 二元 κ 隨 prompt 從 0.20 到 0.64，原文：「We need to be accordingly careful interpreting any claim based on a single prompt」；1.6% 輸出無法解析；限制段說品質「may also vary disproportionately for content that is in different languages」 | [S56] 讀過原文 |
| UMBRELA（Upadhyay 等人 2024） | GPT-4o、zero-shot、temperature 0、0～3 分 | TREC DL 2019～2023：四級 κ 0.31～0.37、二元 κ 0.42～0.50（作者自己說「fair agreement」）；用 nDCG@10 排 run，Kendall τ 0.87～0.94、Spearman 0.97～0.99；各級正確率：0 約 75%，1／2／3 約 50%／30%／45% | [S45] 讀過原文 |
| TREC 2024 RAG 大型研究（Upadhyay 等人，arXiv 2411.08275） | 77 個 run、19 隊、標註池深 20；27 題完整人工標註 | UMBRELA 跟人工的 run 層級 τ：nDCG@20 0.890、nDCG@100 0.944、Recall@100 0.929；每題各自算的 τ 只有 0.553～0.829；讓 LLM 協助人並沒有提高相關；原文「human assessors appear to be stricter than UMBRELA」；作者承認缺少人與人之間的一致性當參照 | [S57] 讀過原文 |
| AutoNuggetizer（TREC 2024 RAG 回答評估） | LLM 自動建立和指派 nugget | 全自動和人工 nugget 分數的 run 層級 τ 0.783（21 題） | [S58] 讀過原文（部分） |
| Faggioli 等人 2023（ICTIR） | 提出「人機協作光譜」 | TREC-8：GPT-3.5 κ 0.38；TREC DL 2021：0.40／0.49；引 Voorhees 2000：兩組人工標註之間的 MAP τ 0.90。循環問題原文：同一模型同時拿來標註和檢索，「its evaluation would be overinflated, possibly with perfect performance」，原理不同的 BM25「might be penalized」 | [S59] 讀過原文 |
| Clarke & Dietz 2024 | 分析 TREC 2024 RAG | τ 0.89 主要來自整體；最前面的名次不準：自動排第 1 的系統人工只排第 5；他們故意送一個利用 LLM 標註的 run（uwc1），自動排第 5、人工排第 28。原文：「LLM-based relevance assessment is effectively just another form of LLM-based re-ranking」；LLM 標註「tend to favor LLM-based ranking systems」；引 Goodhart 定律 | [S60] 讀過原文 |
| Alaofi, Thomas, Scholer, Sanderson 2024（SIGIR-AP） | 測 LLM 標註會不會被騙 | LLM 比人容易標「相關」，所以 LLM 說「不相關」比說「相關」可靠；把查詢字塞進無關段落就能騙到 LLM；原文「relying on overall agreement misses important patterns of failures」 | [S61] 讀過原文（摘要段） |

### 4.2 對我們的偏差風險（推論）

1. **循環**：D 用 LLM 抽條件，E 如果用 LLM 重排（RankGPT 式），再用同一家的 LLM 標註，E 和 D 會被高估[S59][S60]。對策：E 先用非 LLM 的 cross-encoder（bge-reranker-v2-m3）；標註用的模型或至少 prompt 跟系統裡的不同；人工標的 150 對要涵蓋每個系統的前 10 筆。
2. **查詢字偏差**：品名常有「鮭魚」「無穀」這種查詢字，LLM 容易把含查詢字的商品標成相關[S61]，這會偏向 B。排除式查詢（「不要魚」）最危險：商品含「魚」，LLM 反而可能判相關。對策是第 3.2 節的「違反硬條件用規則判 0」。
3. **LLM 比人寬鬆**[S57][S61]：預期 LLM 給的 2 分比人多。要報混淆矩陣，不能只報 κ。
4. **作者標註時不要看到 LLM 的標籤**：先看到會被牽著走，量到的一致性會偏高（推論，這次沒找到專門的文獻）。

### 4.3 一致性指標

| 指標 | 內容 | 來源 |
|---|---|---|
| Cohen's κ | 範圍 −1 到 1，0 代表跟隨機一樣；不考慮順序（0 和 2 弄錯，跟 0 和 1 弄錯算一樣嚴重） | [S56] 讀過原文；「不考慮順序」是推論 |
| 加權 κ | 有序類別用加權：線性或 quadratic，差越多級扣越多 | Sim & Wright 2005 有講加權和不加權（只看到摘要）[S64] |
| Krippendorff's α | 「Any number of observers」、「Any metric … (nominal, ordinal, interval, ratio …)」、「Incomplete or missing data」、「Large and small sample sizes alike, not requiring a minimum」；ordinal 版的距離依各類別出現頻率算 | [S65] 讀過原文（PDF 抽字） |
| Landis & Koch 1977 的分級 | 0.21–0.40 fair、0.41–0.60 moderate、0.61–0.80 substantial、0.81–1 almost perfect | 原文（JSTOR）沒讀到，只看到二手轉述[S62] |
| 對 Landis & Koch 的批評 | McHugh 2012：這套解讀「allows for very little agreement among raters to be described as "substantial"」，主張「any kappa below 0.60 indicates inadequate agreement」，她自己的表 .60–.79 Moderate、.80–.90 Strong。二手來源說 Landis & Koch 的分級沒有實證依據 | [S63] 讀過原文；[S62] 只看到摘要 |

注意：McHugh 把這套分級寫成「Cohen suggested」，一般認為出自 Landis & Koch[S63]。UMBRELA 的四級 κ 0.31～0.37，用 Landis & Koch 是「fair」，用 McHugh 是「minimal」（推論）。Krippendorff 常被引用的門檻（α ≥ .800 可信、.667 以上可下暫定結論）這份文件裡沒找到，沒驗證到。

### 4.4 150 對夠不夠（模擬，[S22]）

設定：人工標籤分布 0／1／2 = 50%／30%／20%，每個樣本數重複 2,000 次，種子 20261223。

| 情境 | 母體值 | n = 50 | n = 100 | **n = 150** | n = 300 |
|---|---|---|---|---|---|
| 一：55% 完全一致、30% 差一級 | κ 0.54、線性加權 0.62、quadratic 0.69 | quadratic ±0.19 | ±0.13 | **±0.11**（不加權 ±0.12） | ±0.07 |
| 二：70% 完全一致、20% 差一級 | κ 0.69、quadratic 0.79 | — | — | quadratic ±0.09 | ±0.06 |

- 公式對照：McHugh 的近似標準誤 SE = √(pₒ(1 − pₒ) ／ (n(1 − pₑ)²))，pₑ = 0.38、κ = 0.6、n = 150 時 SE 0.057，95% 約 ±0.11，跟模擬一致[S63][S22]。
- 解讀（推論）：150 對能分辨「κ ≈ 0.4」和「κ ≈ 0.7」，分不出 0.6 和 0.7。
- 150 對分散在約 40 題裡，同一題的標註彼此相關，不是獨立樣本；實際區間會更寬，要用「以題目為單位」重抽的 bootstrap 算（推論）。
- 這是假設的分布；真正的 κ 和區間要等標完才知道。

### 4.5 系統名次的相關

- τ ≥ 0.9 通常當成「effectively equivalent」，多數論文用 0.9 當門檻；τ_AP 對前段名次的錯誤罰得比較重，因為 Kendall τ「equally penalizes errors both at high and low rankings」[S66]。Voorhees 2000 量到兩組人工標註之間的 τ 是 0.90（Faggioli 轉引）[S59]。
- **只有 5 個系統時**（實測，列舉 120 種排列，[S22]）：τ 只有 11 種可能值（−1.0、−0.8、…、0.8、1.0，每格 0.2）。相鄰兩名對調一次 τ 就是 0.8，所以「τ ≥ 0.9」等於要求名次完全一樣，τ 本身幾乎沒有統計意義。
- 替代做法（推論）：比較 10 組「系統兩兩比」，看人工標籤和 LLM 標籤下「誰贏、顯著與否」一致幾組（x／10）；另外報每一題各自的 τ 分布，以及名次最大掉落[S44]。ARES 也是用「評審排出的系統名次 vs 正確名次的 τ」當評審好不好的標準[S71]。

## 5. 回答評估（簡查）

### 5.1 RAGAS 現況

- 最新版 0.4.4（2026-11-14），Apache-2.0[S67]。Answer Relevancy 和 Context Recall 的頁面都寫舊 API「will be deprecated in version 0.4 and removed in version 1.0」，要改用 collections 底下的新類別[S68][S69]。

| 指標 | 怎麼算 | 要 LLM？ | 要參考答案？ | 來源 |
|---|---|---|---|---|
| Faithfulness | 回答裡被檢索內容支持的說法 ÷ 說法總數 | 要 | 不用 | 前次 [S37] |
| Answer Relevancy（Response Relevancy） | LLM 從回答反推 N 個問題（預設 3，`strictness` 調），算每個跟原問句的 embedding cosine 再平均；只看問句和回答，原文「without evaluating factual accuracy」；cosine 範圍 −1～1，分數不保證在 0～1 | 要 LLM，也要 embeddings | 不用 | [S68] 讀過原文 |
| Context Precision | 相關內容有沒有排在前面；有用 LLM、不用 LLM（字串距離）、比 ID 三種 | 看版本 | 看版本 | 前次 [S38] |
| Context Recall（LLM 版） | 參考答案的說法有幾成被檢索內容支持 | 要 | 要 `reference` | [S69] 讀過原文 |
| Context Recall（NonLLM 版） | 找到的參考段落 ÷ 參考段落總數，字串比對 | 不用 | 要 `reference_contexts` | [S69] 讀過原文 |
| Context Recall（ID 版） | 參考段落 ID 有幾個出現在檢索結果 | 不用 | 要 `reference_context_ids` | [S69] 讀過原文 |

對我們（推論）：第 10 個 slice 的相關集合本來就是商品 ID，Context Recall／Precision 用 ID 版就等於 Recall@k、Precision@k，不需要 RAGAS；回答的引用我們已經用程式逐字比對原文（前次 §4.2），比 LLM 版 faithfulness 可靠。

### 5.2 這些自動指標可靠嗎

| 研究 | 內容 | 來源 |
|---|---|---|
| RAGAS 原論文（Es 等人 2023） | WikiEval：50 個維基頁面、2 位標註者（兩人一致率 faithfulness 和 context relevance 約 95%、answer relevance 約 90%）。比「兩個答案哪個好」跟人一致的比例，RAGAS／GPT Score／GPT Ranking：faithfulness 0.95／0.72／0.54、answer relevance 0.78／0.52／0.40、context relevance 0.70／0.63／0.52；作者說 context relevance 最難 | [S70] 讀過原文（PDF 抽字） |
| ARES（Saad-Falcon 等人 2023） | 跟 RAGAS 0.0.18（很舊的版本）比：系統名次的 Kendall τ 平均高 0.065（context relevance）和 0.132（answer relevance）；用約 150 筆以上人工標註搭配 PPI（prediction-powered inference）修正 LLM 評分、給信賴區間；評審好不好看 τ 是否 > 0.9。作者批評 RAGAS「based on a handful of heuristic hand-written prompts」 | [S71] 讀過原文（PDF 抽字） |
| GroUSE（2024） | 「existing automated RAG evaluation frameworks often overlook important failure modes, even when using GPT-4 as a judge」；「correlation with GPT-4 is an incomplete proxy」 | [S72] 只看到摘要 |
| 其他小研究 | 電信、氣候 QA 等領域報 86～93% 的一致率，樣本都小 | [S73] 只看到摘要 |

限制（推論）：RAGAS 自己的驗證樣本小、比的是「兩個答案誰比較好」而不是分數本身準不準，而且是作者自己評自己；0.4.x 沒找到獨立驗證。ARES 的「少量人工＋PPI 修正」跟我們的「150 對人工＋LLM 全標」是同一個想法，之後可以參考。

### 5.3 LLM 當評審的偏差（Zheng 等人 2023，MT-Bench）

| 偏差 | 數字 | 來源 |
|---|---|---|
| 位置 | 兩個答案對調後判斷不變的比例：Claude-v1 23.8%（75% 偏向第一個）、GPT-3.5 46.2%、GPT-4 65.0%；原文「Only GPT-4 outputs consistent results in more than 60% of cases」 | [S74] 讀過原文 |
| 冗長 | 把答案的清單換句話說再重複一遍（23 題），評審仍判長的贏：Claude-v1 91.3%、GPT-3.5 91.3%、GPT-4 8.7% | [S74] 讀過原文 |
| 偏好自己 | 跟人比，GPT-4 給自己的勝率高約 10%、Claude-v1 高約 25%；作者說資料少、「cannot determine whether the models exhibit a self-enhancement bias」 | [S74] 讀過原文 |
| 數學推理 | 10 題：預設 prompt 錯 14/20、CoT 錯 6/20、附參考答案錯 3/20 | [S74] 讀過原文 |
| 減輕 | 對調位置各判一次，兩次都贏才算贏；few-shot 讓 GPT-4 一致性從 65.0% 到 77.5%，但成本約 4 倍 | [S74] 讀過原文 |
| 跟人的一致率 | 不算平手時 GPT-4 對人 85%，人對人 81%；「over 80%, the same level of agreement between humans」 | [S74] 讀過原文 |

## 6. Tracing（簡查）

### 6.1 OpenTelemetry GenAI semantic conventions

| 項目 | 內容 | 來源 |
|---|---|---|
| 位置和版本 | 主 repo 的 gen-ai 文件只剩「This page has moved」；搬到 `open-telemetry/semantic-conventions-genai`，第一版 v0.1.0（2026-11-21），依賴 semantic-conventions v1.45.0 | [S75] 讀過原文 |
| 穩定度 | 所有 gen_ai 的 span 和屬性都是 **Development**；只有共用的 `error.type`、`server.*` 是 Stable | [S75] 讀過原文 |
| span 名稱 | inference、embeddings：`{gen_ai.operation.name} {gen_ai.request.model}`（缺屬性時只用 operation），span kind CLIENT；retrieval：`{gen_ai.operation.name}`，span kind INTERNAL | [S75] 讀過原文 |
| `gen_ai.operation.name` | chat、generate_content、text_completion、embeddings、retrieval、execute_tool、invoke_agent、invoke_workflow、create_agent 等 | [S75] 讀過原文 |
| 用量屬性 | 必填 `gen_ai.operation.name`、`gen_ai.provider.name`；建議填 `gen_ai.usage.input_tokens`、`gen_ai.usage.output_tokens`；有值才填 `gen_ai.usage.cache_read.input_tokens`、`gen_ai.usage.cache_write.input_tokens`（v0.1.0 從 `cache_creation` 改名）、`gen_ai.usage.reasoning.output_tokens`；供應商同時回報計費和實際 token 時填計費的 | [S75] 讀過原文 |
| 改名 | `gen_ai.system` 在 v1.41.0 已 Deprecated，「Replaced by `gen_ai.provider.name`」 | [S76] 讀過原文 |
| `OTEL_SEMCONV_STABILITY_OPT_IN` | v1.41.0：設 `gen_ai_latest_experimental` 才輸出最新實驗版，不設就照 1.36.0 以前的；新 repo v0.1.0 把這段指引移除了 | [S75][S76] 讀過原文 |
| 檢索和重排 | `gen_ai.retrieval` span 有 `gen_ai.retrieval.top_k`（建議）、`gen_ai.retrieval.documents`（`[{id, score}]`，選填）、`gen_ai.retrieval.query.text`（選填）；檢索裡的 embeddings、資料庫查詢、reranking「SHOULD be reported following their own conventions」；**沒有專門給 rerank 的 span** | [S75] 讀過原文 |
| 評估結果 | 有 `gen_ai.evaluation.result` event（Development），掛在被評估的 span 底下 | [S75] 讀過原文 |

### 6.2 Langfuse 和 Phoenix

| 工具 | 授權 | 本機跑要什麼 | 什麼資料會離開電腦 | 來源 |
|---|---|---|---|---|
| Langfuse 自架 | `ee/` 以外 MIT；部分附加功能要授權金鑰 | web、worker 兩個容器＋PostgreSQL、Redis（或 Valkey）、ClickHouse、S3 相容儲存；Docker Compose 只適合「Local use and small single-VM deployments」 | OSS 版送彙總數字（trace、observation、score 筆數、專案數），原文「does not send raw traces, prompts, observations, scores」；`TELEMETRY_ENABLED=false` 可關；另有 newsletter 步驟、版本檢查、內建助理會連外 | [S77][S78][S79] 讀過原文；預設開啟是推論（頁面沒寫預設值） |
| Langfuse Cloud | — | — | prompt 和回答全文送到它的資料區域：US（Oregon）、EU（Ireland）、JP（Tokyo）、HIPAA（Oregon） | [S80] 讀過原文；「全文送出」是推論 |
| Arize Phoenix | **Elastic License 2.0**（不是 OSI 開源授權）；最新 23.2.0 | `pip install arize-phoenix` 再 `phoenix serve`（或 `uvx arize-phoenix serve`），介面在 localhost:6006；「built on OpenTelemetry」；預設 SQLite，可改 PostgreSQL（`PHOENIX_SQL_DATABASE_URL`） | 預設開 `PHOENIX_TELEMETRY_ENABLED`，原文「Only basic web analytics」，不含 trace；會從 GitHub 抓模型價格；`PHOENIX_ALLOW_EXTERNAL_RESOURCES=false` 完全不連外 | [S81][S82] 讀過原文 |
| OpenInference（Phoenix 用的命名） | — | 建在 OTel span 上，「Every OpenInference trace is a valid OTLP trace」；span 種類有 LLM、RETRIEVER、RERANKER、EMBEDDING、EVALUATOR 等；token 用 `llm.token_count.prompt`／`completion`；重排有 `reranker.input_documents`、`reranker.output_documents`、`reranker.model_name`、`reranker.top_k` | 只輸出 `gen_ai.*` 的模式原文寫「is lossy」，reranker 屬性會丟掉 | [S83] 讀過原文 |

### 6.3 本機 PostgreSQL 的 trace 表要不要照 OTel 命名（推論）

合理，照抄名字，但記下版本：

- LLM 呼叫的欄位用 `gen_ai.operation.name`、`gen_ai.provider.name`、`gen_ai.request.model`、`gen_ai.response.model`、`gen_ai.usage.input_tokens`、`gen_ai.usage.output_tokens`、`gen_ai.usage.cache_read.input_tokens`、`error.type`，都對得上現在 `data/logs/llm_usage.jsonl` 記的東西。再加 trace_id、span_id、parent_span_id、開始和結束時間，以後要轉成 OTLP 匯到 Phoenix 或 Langfuse，主要只是改欄位名。
- 規範還在 Development，而且改過名（`gen_ai.system` → `gen_ai.provider.name`、`cache_creation` → `cache_write`），所以表上加一個 `semconv_version`（例如 `genai-v0.1.0`）。
- 檢索步驟用 `gen_ai.retrieval` span 記 `top_k` 和 `documents`（`[{id, score}]`）；BM25、SQL 篩選、rerank 沒有 OTel 專屬名稱，用自己的 `petfood.*` 屬性，rerank 可以參考 OpenInference 的 `reranker.*`。
- 不架 Langfuse（四個服務太重）；Phoenix 留給之後「想要一個看 trace 的介面」時再用，要注意 ELv2 和預設的網頁使用統計。

## 7. 對第 10 個 slice 的建議

| 優先 | 建議 | 依據 |
|---|---|---|
| 必須 | **B 用 bm25s（預設 `method="lucene"`），斷詞用「中文字元二元組＋英數字整串（轉小寫）」**，自己傳 splitter；索引文字跟向量化一樣用 `embeddings.text_for`。不動資料庫、不裝 PG 擴充套件 | 1.1～1.4；[S6][S7][S20][S21]；推論 |
| 必須 | 寫一則 ADR 記下「B 是比較用的 baseline，不是正式功能」，以及為什麼不用 jieba（詞典缺「鮪魚」「無穀」等詞）和 PG 擴充套件（PGDG 沒有、AGPL、要換映像檔） | 結論 2、3；[S2][S19][S22] |
| 必須 | **reranker 先試 bge-reranker-v2-m3 的 int8 ONNX（fastembed，0.57 GB）**，用 `uv run --with` 的暫時環境或另一個 dependency group，模型約 0.57 GB，下載前先確認硬碟空間。重排 D 的前 20 筆。先在 CPU 量 p50／p95，太慢再試 GTX 1660 SUPER（fp16） | 2.2、2.6；[S23][S27][S32] |
| 應該 | 第二個 reranker：Qwen3-Reranker-0.6B（Apache-2.0、可寫任務指令）或 bge-reranker-base（較小、較快）。LLM 列表式重排（gpt-5.4-mini）放「之後」：它跟標註用的 LLM 同一家，有循環問題 | 2.2～2.4；4.2；[S39][S59][S60] |
| 不做 | jina-reranker-v2（CC BY-NC）、mxbai v1（只有英文）、Cohere（付費，trial 不能商用） | [S26][S28][S34][S35] |
| 必須 | **標註池：5 個系統各取前 20 筆**（E 也進池），去重後交給標註；只報 @10 指標，每個系統都報 Judged@10。之後新加系統，Judged@10 < 100% 就先補標 | 3.1、3.4；[S42][S44][S46] |
| 必須 | **違反硬條件（用 30 題標準答案的 `expected` 條件和現有規則判斷）直接標 0**，LLM 和人只判模糊需求；這也是「違反條件率」這個指標的來源 | 3.2；4.2；推論 |
| 必須 | **題數：約 40 題** = 現有 30 題＋約 10 題模糊需求較重的題目（挑嘴、軟一點、小顆粒、適口性）。條件能完全決定的題目 D 和 E 幾乎不會有差別 | 3.5；[S50][S51][S52]；推論 |
| 必須 | **人工標約 150 對，分層抽樣**：每題至少 3 對、每個系統的前 10 筆都有、LLM 給 0／1／2 各有一定比例；人工標的時候看不到 LLM 的標籤。時間夠就標到 200～300 對（300 對時 κ 區間約 ±0.07） | 4.4；[S22][S63] |
| 必須 | **一致性主要數字用 quadratic 加權 Cohen's κ**，另外報不加權 κ、二元 κ（≥ 2 才算相關，方便跟 UMBRELA 等文獻比）、Krippendorff's α（ordinal）、混淆矩陣；信賴區間用以題目為單位的 bootstrap。解讀不要只套 Landis & Koch | 4.3、4.4；[S45][S56][S63][S65] |
| 必須 | **系統名次的檢查**：人工 150 對和 LLM 標籤各算一次 10 組兩兩比較，報「誰贏、是否顯著」一致幾組；Kendall τ 只當參考（5 個系統的 τ 每格 0.2） | 4.5；[S22][S66] |
| 必須 | **顯著性：題目層級配對的 randomization（排列）檢定**（排列 ≥ 10 萬次），事先定好 4 組主要比較（C vs A、C vs B、D vs C、E vs D）用 Holm 校正；t 檢定當對照；不用 Wilcoxon、sign、bootstrap-shift | 3.6；[S52][S53] |
| 必須 | 指標：nDCG@10（分級，線性增益當主要、指數增益當敏感度分析）、Recall@10 和 MRR（≥ 2 算相關，另報 ≥ 1）、違反條件率、延遲 p50／p95、每題成本。用 ir_measures 或 ranx，或自己寫並用它們對一次答案 | 3.3；[S46][S47] |
| 應該 | 標註 LLM 跟系統裡的 LLM 分開：至少 prompt 不同；免費額度內可以考慮第一組的較大模型，但每天只有 25 萬 token（前次 §3.2），要先用 `--limit 5` 量每對的 token 數再估要幾天 | 4.2；前次 [S7] |
| 應該 | 做一次 Zobel 式「留一個系統」檢查，看標註池偏差有多大 | 3.1；[S42] |
| 之後 | 回答評估：引用檢查維持程式版；LLM 評審用對調位置、兩次都贏才算；參考 ARES 的「少量人工＋PPI」修正 | 5.2、5.3；[S71][S74] |
| 之後 | Tracing：存在本機 PostgreSQL，欄位照 OTel `gen_ai.*` 命名並加 `semconv_version`；需要介面時再接 Phoenix | 6.3；[S75][S81] |

## 8. 無法驗證或沒讀到的

- **所有開源 reranker 的 CPU／GTX 1660 延遲**：官方都沒公布；2.6 節是推論。沒有下載模型實測（調查階段不下載大模型）。
- **PyTorch／onnxruntime 能不能在這個 WSL2 用 CUDA**：只確認 `nvidia-smi` 正常；GTX 1660 SUPER 是 Turing 是推論。
- **ckip-transformers 的 CPU 速度**：README 沒有數字；沒有實測（模型要下載）。它表上 jieba 81.18% 是用哪個詞典也沒寫。
- **pg_jieba 能不能在 PG17 編譯**、zhparser 用 SCWS 繁體詞典的效果、ParadeDB 的 jieba 用哪個詞典：都沒試、文件沒寫。
- **PGDG 以外的套件來源**：只查了 PGDG trixie 的 `Packages.gz`；pg_bigm、zhparser 有沒有其他 Debian 套件來源沒查。
- **Cohere 官方單價**：定價頁沒寫，只看到第三方的每 1,000 次 US$2（摘要）；v3.5 停用的消息只看到第三方（摘要）。
- **mxbai v2 的「Chinese」用哪個資料集、A100 延遲一次排幾篇**：卡片沒寫。FlashRank MultiBERT 的參數量是用檔案大小推的。
- **所有 reranker 對繁體中文的分數**：沒有公開數字。
- **Carterette 2012 的多重比較建議**：PDF 連線逾時，沒有摘要。
- **Sakai 2007（condensed list）、Sakai 2016（題數設計）**：只讀到摘要，沒看到題數表。
- **Landis & Koch 1977 原文、Sim & Wright 2005 的樣本數表**：付費牆，沒讀到；Krippendorff 的 .800／.667 門檻在 2011 這份文件裡沒找到。
- **Järvelin & Kekäläinen 2002、Burges 2005 原文**：沒讀；線性和指數增益的定義來自 ir_measures、ranx 文件。TREC DL 2020 overview 沒讀，分級規則只引 2019。
- **ranx 預設檢定**：文件前後矛盾；分級 qrels 怎麼轉成二元，文件沒寫。
- **「作者標註時不要看 LLM 標籤」**：這次沒找到專門的文獻，是推論。
- **OpenAI 免費額度排除的「evals」**是指 OpenAI 的 Evals 產品，還是任何拿來評估的呼叫：前次調查只讀到這個字，沒有定義（前次 [S7]）。用免費額度跑 LLM 標註之前要再確認。
- **opentelemetry.io 網站上的 GenAI 頁面**：沒讀，改讀 GitHub 原始檔；Langfuse `ee/LICENSE` 條款沒讀；Langfuse 遙測預設開啟是推論；Phoenix 的 SQLite「temporary folder」和 `PHOENIX_WORKING_DIR`（`~/.phoenix/`）的關係沒查清楚。
- **RAGAS 0.4.x 的獨立驗證**：沒找到；ARES 比的是 0.0.18。GroUSE 和幾個小研究只看到摘要。
- **模擬的 κ 區間**用的是假設的標籤分布，不是本專案的資料。

## 來源

存取日期都是 2026-12-23。

| # | 來源 | 網址 | 等級 |
|---|---|---|---|
| S1 | jieba README（繁體、詞典、搜尋模式、速度、MIT） | https://github.com/fxsjy/jieba/blob/master/README.md | 讀過原文（原始檔） |
| S2 | jieba `extra_dict/dict.txt.big`（8,583,143 bytes、584,429 行） | https://github.com/fxsjy/jieba/raw/master/extra_dict/dict.txt.big | 讀過原文（下載後查詞） |
| S3 | ckip-transformers README（繁體斷詞 F1、GPL-3.0、device） | https://github.com/ckiplab/ckip-transformers/blob/master/README.rst | 讀過原文（原始檔） |
| S4 | Hugging Face 模型 API：ckiplab/bert-base-chinese-ws、ckiplab/albert-tiny-chinese-ws（license:gpl-3.0） | https://huggingface.co/api/models/ckiplab/bert-base-chinese-ws | 讀過原文 |
| S5 | rank_bm25 README | https://github.com/dorianbrown/rank_bm25/blob/master/README.md | 讀過原文（原始檔） |
| S6 | bm25s README（速度、BM25 變體、預設 lucene、mmap） | https://github.com/xhluca/bm25s/blob/main/README.md | 讀過原文（原始檔） |
| S7 | bm25s `bm25s/tokenization.py`（預設 splitter `(?u)\b\w\w+\b`） | https://github.com/xhluca/bm25s/blob/main/bm25s/tokenization.py | 讀過原文（原始碼） |
| S8 | Lù〈BM25S: Orders of magnitude faster lexical search via eager sparse scoring〉arXiv:2407.03618 | https://arxiv.org/abs/2407.03618 | 讀過原文（摘要） |
| S9 | GitHub API：各 repo 的授權、最後 push、release、最後 commit（fxsjy/jieba、ckiplab/ckip-transformers、dorianbrown/rank_bm25、xhluca/bm25s、pgbigm/pg_bigm、amutu/zhparser、jaiminpan/pg_jieba、paradedb/paradedb、supervc-stack/VectorChord-bm25、supervc-stack/pg_tokenizer.rs、timescale/pg_textsearch） | https://api.github.com/repos/xhluca/bm25s （其他同格式） | 讀過原文 |
| S10 | PyPI JSON API：jieba 0.42.1、rank-bm25 0.2.2、bm25s 0.3.17、ckip-transformers 0.3.4 | https://pypi.org/pypi/bm25s/json （其他同格式） | 讀過原文 |
| S11 | pg_bigm README 與 1.2 文件（PostgreSQL License、測過 PG 9.1～19、LIKE 加速、bigm_similarity） | https://github.com/pgbigm/pg_bigm/blob/REL1_2_STABLE/docs/pg_bigm_en.md | 讀過原文（原始檔） |
| S12 | zhparser README、CHANGELOG（2.4，2026-06-06，CI PG 16／17／18）、COPYRIGHT；Docker Hub `zhparser/zhparser` 標籤 | https://github.com/amutu/zhparser ；https://hub.docker.com/r/zhparser/zhparser/tags | 讀過原文 |
| S13 | pg_jieba README | https://github.com/jaiminpan/pg_jieba | 讀過原文（原始檔） |
| S14 | ParadeDB 文件：Chinese Compatible、Lindera、Jieba tokenizer | https://www.paradedb.com/docs/reference/tokenizers/available-tokenizers/jieba.md （另兩頁同目錄 `chinese-compatible.md`、`lindera.md`） | 讀過原文 |
| S15 | ParadeDB 自架安裝文件、GitHub release v0.28.3 的 .deb 清單、LICENSE（AGPL-3.0）、llms.txt（Community 版） | https://www.paradedb.com/docs/operate/deploy/self-hosted/extension.md ；https://github.com/paradedb/paradedb/releases/tag/v0.28.3 | 讀過原文 |
| S16 | VectorChord-bm25 README、LICENSE、release 0.3.0 | https://github.com/supervc-stack/VectorChord-bm25 | 讀過原文（原始檔） |
| S17 | pg_tokenizer.rs README、docs/04-usage.md | https://github.com/supervc-stack/pg_tokenizer.rs | 讀過原文（原始檔） |
| S18 | pg_textsearch README（BM25、PG 17～19、text_config、中文要搭 zhparser） | https://github.com/timescale/pg_textsearch | 讀過原文（原始檔） |
| S19 | PGDG APT 套件索引 trixie-pgdg（有 `postgresql-17-pg-textsearch` 1.6.1、`postgresql-17-rum`；沒有 bigm、zhparser、jieba、pg-search、vchord） | https://apt.postgresql.org/pub/repos/apt/dists/trixie-pgdg/main/binary-amd64/Packages.gz | 讀過原文 |
| S20 | Lucene 9.12 CJKAnalyzer Javadoc | https://lucene.apache.org/core/9_12_0/analysis/common/org/apache/lucene/analysis/cjk/CJKAnalyzer.html | 讀過原文 |
| S21 | Anserini `AnalyzerMap.java`（`"zh"` → CJKAnalyzer） | https://github.com/castorini/anserini/blob/master/src/main/java/io/anserini/analysis/AnalyzerMap.java | 讀過原文（原始碼） |
| S22 | 本專案實測（2026-12-23 00:34～00:56）：`nproc` 12、`free -h`（11 GiB，可用約 3.8 GiB）、`nvidia-smi`（GTX 1660 SUPER 6,144 MiB、driver 537.13、CUDA 12.2）、`lscpu`（i5-12400）；`petfood-db-1` 唯讀 SQL：`core.product_public` 104,767 筆、品名平均 16.0 字、原料平均 73.3 字（中位數 31），各詞在品名／原料的筆數；抽 3,000 筆比較 jieba 預設詞典、`dict.txt.big`、字元二元組（jieba 0.42.1，暫時環境）；numpy 模擬 kappa 信賴區間（種子 20261223）；列舉 5 個系統 120 種排列的 Kendall τ | 暫存目錄，不 commit | 實測 |
| S23 | BAAI/bge-reranker-v2-m3 模型卡與 HF API | https://huggingface.co/BAAI/bge-reranker-v2-m3 | 讀過原文 |
| S24 | BAAI/bge-reranker-base 模型卡（C-MTEB Reranking） | https://huggingface.co/BAAI/bge-reranker-base | 讀過原文 |
| S25 | BAAI/bge-reranker-large 模型卡 | https://huggingface.co/BAAI/bge-reranker-large | 讀過原文 |
| S26 | jinaai/jina-reranker-v2-base-multilingual 模型卡 | https://huggingface.co/jinaai/jina-reranker-v2-base-multilingual | 讀過原文 |
| S27 | Qwen/Qwen3-Reranker-0.6B 模型卡（CMTEB-R 表） | https://huggingface.co/Qwen/Qwen3-Reranker-0.6B | 讀過原文 |
| S28 | mixedbread-ai/mxbai-rerank-xsmall-v1 模型卡（v1 系列） | https://huggingface.co/mixedbread-ai/mxbai-rerank-xsmall-v1 | 讀過原文 |
| S29 | mixedbread-ai/mxbai-rerank-base-v2 模型卡（v2 系列） | https://huggingface.co/mixedbread-ai/mxbai-rerank-base-v2 | 讀過原文 |
| S30 | FlashRank README | https://github.com/PrithivirajDamodaran/FlashRank | 讀過原文 |
| S31 | google-research/bert `multilingual.md`（語言清單含 Chinese (Traditional)） | https://github.com/google-research/bert/blob/master/multilingual.md | 讀過原文 |
| S32 | fastembed v0.10.0 `onnx_text_cross_encoder.py`（支援的 reranker、授權、大小） | https://github.com/qdrant/fastembed/blob/v0.10.0/fastembed/rerank/cross_encoder/onnx_text_cross_encoder.py | 讀過原文（原始碼） |
| S33 | onnx-community/bge-reranker-v2-m3-ONNX | https://huggingface.co/onnx-community/bge-reranker-v2-m3-ONNX | 讀過原文 |
| S34 | Cohere Rerank 文件 | https://docs.cohere.com/docs/rerank | 讀過原文 |
| S35 | Cohere Pricing（計費單位） | https://cohere.com/pricing | 讀過原文 |
| S36 | Cohere Rate limits | https://docs.cohere.com/docs/rate-limits | 讀過原文 |
| S37 | Cohere Data usage policy | https://cohere.com/data-usage-policy | 讀過原文 |
| S38 | 第三方的 Cohere Rerank 價格與停用消息（Pinecone、Vercel、AWS、OpenRouter） | 搜尋「Cohere rerank v3.5 price per 1000 searches」 | 只看到摘要 |
| S39 | Sun et al.〈Is ChatGPT Good at Search? Investigating LLMs as Re-Ranking Agents〉EMNLP 2023，arXiv:2304.09542 | https://arxiv.org/abs/2304.09542 | 讀過原文（PDF 抽字） |
| S40 | RankGPT repo | https://github.com/sunnweiwei/RankGPT | 讀過原文 |
| S41 | FlashAttention README（支援的 GPU 架構） | https://github.com/Dao-AILab/flash-attention | 讀過原文 |
| S42 | Zobel〈How Reliable are the Results of Large-Scale IR Experiments?〉SIGIR 1998 | https://www.cs.cornell.edu/courses/cs574/2002fa/assignments.org/zobel-sigir98.pdf | 讀過原文（PDF 抽字） |
| S43 | Buckley, Dimmick, Soboroff, Voorhees〈Bias and the limits of pooling for large collections〉IRJ 2007 | https://tsapps.nist.gov/publication/get_pdf.cfm?pub_id=51236 | 讀過原文（摘要＋前言） |
| S44 | Craswell et al.〈Overview of the TREC 2019 Deep Learning Track〉arXiv:2003.07820 | https://arxiv.org/abs/2003.07820 | 讀過原文（PDF 抽字，第 5 節） |
| S45 | Upadhyay et al.〈UMBRELA〉arXiv:2406.06519 | https://arxiv.org/html/2406.06519v1 | 讀過原文 |
| S46 | ir_measures Measures 文件 | https://ir-measur.es/en/latest/measures.html | 讀過原文 |
| S47 | ranx Metrics 文件 | https://amenra.github.io/ranx/metrics/ | 讀過原文 |
| S48 | Buckley & Voorhees〈Retrieval evaluation with incomplete information〉SIGIR 2004 | https://tsapps.nist.gov/publication/get_pdf.cfm?pub_id=150469 | 讀過原文 |
| S49 | Sakai〈Alternatives to Bpref〉SIGIR 2007 | https://doi.org/10.1145/1277741.1277756 | 只看到摘要 |
| S50 | Voorhees & Buckley〈The effect of topic set size on retrieval experiment error〉SIGIR 2002 | https://nist.gov/publications/effect-topic-set-size-retrieval-experiment-error | 讀過原文（摘要） |
| S51 | Sakai〈Topic set size design〉IRJ 2016 | https://link.springer.com/content/pdf/10.1007/s10791-015-9273-z.pdf | 只看到摘要（Semantic Scholar API） |
| S52 | Smucker, Allan, Carterette〈A Comparison of Statistical Significance Tests for IR Evaluation〉CIKM 2007 | https://ciir-publications.cs.umass.edu/getpdf.php?id=744 | 讀過原文 |
| S53 | Urbano, Lima, Hanjalic〈Statistical Significance Testing in IR: Type I, II and III Errors〉SIGIR 2019，arXiv:1905.11096 | https://arxiv.org/pdf/1905.11096v2.pdf | 讀過原文（摘要、建議、相關段） |
| S54 | Carterette〈Multiple testing in statistical analysis of systems-based IR experiments〉TOIS 2012 | http://ir.cis.udel.edu/~carteret/papers/TOIS-2011-0053.pdf | 沒讀到（連線逾時） |
| S55 | ranx compare 文件 | https://amenra.github.io/ranx/compare/ | 讀過原文 |
| S56 | Thomas, Spielman, Craswell, Mitra〈Large language models can accurately predict searcher preferences〉arXiv:2309.10621 | https://arxiv.org/html/2309.10621v1 | 讀過原文 |
| S57 | Upadhyay et al.〈A Large-Scale Study of Relevance Assessments with LLMs: An Initial Look〉arXiv:2411.08275 | https://arxiv.org/html/2411.08275v1 | 讀過原文 |
| S58 | Pradeep et al.〈Initial Nugget Evaluation Results for the TREC 2024 RAG Track with the AutoNuggetizer Framework〉arXiv:2411.09607 | https://arxiv.org/html/2411.09607v1 | 讀過原文（部分） |
| S59 | Faggioli et al.〈Perspectives on Large Language Models for Relevance Judgment〉ICTIR 2023，arXiv:2304.09161 | https://arxiv.org/html/2304.09161v1 | 讀過原文 |
| S60 | Clarke & Dietz〈LLM-based relevance assessment still can't replace human relevance assessment〉arXiv:2412.17156 | https://arxiv.org/html/2412.17156v1 | 讀過原文 |
| S61 | Alaofi, Thomas, Scholer, Sanderson〈LLMs can be Fooled into Labelling a Document as Relevant〉SIGIR-AP 2024，arXiv:2501.17969 | https://arxiv.org/html/2501.17969v1 | 讀過原文（摘要段） |
| S62 | Landis & Koch 1977 的分級與批評（二手轉述） | https://en.wikipedia.org/wiki/Cohen%27s_kappa ；https://imaging.mrc-cbu.cam.ac.uk/statswiki/FAQ/kappa/magnitude | 只看到摘要 |
| S63 | McHugh〈Interrater reliability: the kappa statistic〉Biochemia Medica 2012 | https://www.biochemia-medica.com/assets/images/upload/xml_tif/McHugh_ML_Interrater_reliability.pdf | 讀過原文 |
| S64 | Sim & Wright〈The kappa statistic in reliability studies〉Physical Therapy 2005 | https://academic.oup.com/ptj/article/85/3/257/2805933 | 只看到摘要 |
| S65 | Krippendorff〈Computing Krippendorff's Alpha-Reliability〉2011 | https://www.asc.upenn.edu/sites/default/files/2021-03/Computing%20Krippendorff%27s%20Alpha-Reliability.pdf | 讀過原文（PDF 抽字） |
| S66 | Yilmaz, Aslam, Robertson〈A New Rank Correlation Coefficient for Information Retrieval〉SIGIR 2008 | https://www.ccs.neu.edu/home/jaa/tmp/RankCorrelation.pdf | 讀過原文（摘要＋前言） |
| S67 | PyPI ragas（0.4.4，2026-11-14，Apache-2.0） | https://pypi.org/pypi/ragas/json | 讀過原文 |
| S68 | Ragas：Answer Relevancy | https://docs.ragas.io/en/stable/concepts/metrics/available_metrics/answer_relevance/ | 讀過原文 |
| S69 | Ragas：Context Recall | https://docs.ragas.io/en/stable/concepts/metrics/available_metrics/context_recall/ | 讀過原文 |
| S70 | Es et al.〈RAGAS: Automated Evaluation of Retrieval Augmented Generation〉arXiv:2309.15217 | https://arxiv.org/abs/2309.15217 | 讀過原文（PDF 抽字） |
| S71 | Saad-Falcon et al.〈ARES: An Automated Evaluation Framework for RAG Systems〉arXiv:2311.09476 | https://arxiv.org/abs/2311.09476 | 讀過原文（PDF 抽字） |
| S72 | GroUSE，arXiv:2409.06595 | https://arxiv.org/abs/2409.06595 | 只看到摘要 |
| S73 | 其他 RAG 評估小研究（arXiv:2407.12873、arXiv:2505.15633 等） | 搜尋「RAGAS faithfulness human agreement evaluation study」 | 只看到摘要 |
| S74 | Zheng et al.〈Judging LLM-as-a-Judge with MT-Bench and Chatbot Arena〉arXiv:2306.05685 | https://arxiv.org/abs/2306.05685 | 讀過原文（PDF 抽字） |
| S75 | OpenTelemetry semantic-conventions-genai（v0.1.0、CHANGELOG、docs、registry 的 inference／embeddings／retrieval span、evaluation） | https://github.com/open-telemetry/semantic-conventions-genai | 讀過原文（原始檔） |
| S76 | OpenTelemetry semantic-conventions v1.41.0 GenAI 屬性登錄 | https://github.com/open-telemetry/semantic-conventions/blob/v1.41.0/docs/registry/attributes/gen-ai.md | 讀過原文（原始檔） |
| S77 | Langfuse LICENSE | https://github.com/langfuse/langfuse/blob/main/LICENSE | 讀過原文 |
| S78 | Langfuse Self-hosting | https://langfuse.com/self-hosting | 讀過原文 |
| S79 | Langfuse 自架遙測與設定 | https://langfuse.com/self-hosting/security/telemetry ；https://langfuse.com/self-hosting/configuration | 讀過原文 |
| S80 | Langfuse Data regions | https://langfuse.com/security/data-regions | 讀過原文 |
| S81 | Arize Phoenix README、PyPI | https://github.com/Arize-ai/phoenix | 讀過原文 |
| S82 | Phoenix Self-hosting configuration | https://arize.com/docs/phoenix/self-hosting/configuration | 讀過原文 |
| S83 | OpenInference spec | https://github.com/Arize-ai/openinference/tree/main/spec | 讀過原文 |

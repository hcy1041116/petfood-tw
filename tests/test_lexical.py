"""Keyword retrieval: bigram and dictionary tokenizers, a vocabulary mined from the
products themselves, and the BM25 index."""

from petfood import lexical

# ── bigrams (system B) ───────────────────────────────────────────────────


def test_bigrams_overlap_and_ignore_meaning():
    assert lexical.bigram_tokens("鮪魚雞肉主食罐") == [
        "鮪魚",
        "魚雞",
        "雞肉",
        "肉主",
        "主食",
        "食罐",
    ]


def test_a_lone_chinese_character_is_kept():
    assert lexical.bigram_tokens("不要 魚") == ["不要", "魚"]


def test_latin_and_numbers_stay_whole_and_lowercase_after_width_folding():
    assert lexical.bigram_tokens("ＲＯＹＡＬ皇家 30% 貓") == ["royal", "皇家", "30%", "貓"]


def test_punctuation_splits_runs():
    assert lexical.bigram_tokens("雞肉、鮭魚") == ["雞肉", "鮭魚"]


# ── vocabulary from the products ─────────────────────────────────────────


def test_ingredient_items_become_words_when_common_enough():
    texts = ["雞肉、鮭魚油、維生素E", "雞肉，鮭魚油", "雞肉、少見原料"]
    vocab = lexical.ingredient_vocabulary(texts, min_count=2)
    assert vocab == {"雞肉": 3, "鮭魚油": 2}


def test_ingredient_items_drop_numbers_and_single_characters():
    texts = ["水、100mg、雞肉"] * 3
    assert lexical.ingredient_vocabulary(texts, min_count=1) == {"雞肉": 3}


def _names() -> list[str]:
    # 無穀 appears in varied contexts (high boundary entropy on both sides);
    # 主食 is always followed by 罐, so 主食 alone is not a word here but 主食罐 is.
    left = "甲乙丙丁戊己庚辛壬癸"
    right = "子丑寅卯辰巳午未申酉"
    names = [f"{a}無穀{b}" for a in left for b in right]
    names += [f"{a}主食罐{b}" for a in left for b in right]
    names += [f"{a}{b}" for a in left for b in right]  # background pairs
    return names


def test_new_words_are_found_by_count_cohesion_and_free_boundaries():
    words = lexical.discover_words(_names(), min_count=20, min_pmi=1.0, min_entropy=1.5)
    assert "無穀" in words
    assert "主食罐" in words


def test_a_fragment_that_always_has_the_same_neighbour_is_not_a_word():
    words = lexical.discover_words(_names(), min_count=20, min_pmi=1.0, min_entropy=1.5)
    assert "主食" not in words
    assert "食罐" not in words


def test_two_common_characters_side_by_side_by_chance_are_not_a_word():
    # 的 and 是 are everywhere; 的是 shows up 30 times with varied neighbours, but no
    # more often than chance predicts, so its PMI is low
    left = "甲乙丙丁戊己庚辛壬癸"
    right = "子丑寅卯辰巳午未申酉"
    combos = [(a, b) for a in left for b in right]
    names = [f"{left[i % 10]}的是{right[i * 7 % 10]}" for i in range(30)]
    names += [f"{a}的{b}" for a, b in combos] * 10
    names += [f"{a}是{b}" for a, b in combos] * 10
    words = lexical.discover_words(names, min_count=20, min_pmi=1.0, min_entropy=1.5)
    assert "的是" not in words


# ── dictionary tokenizer (system B2) ─────────────────────────────────────


def _tiny_dictionary(tmp_path):
    path = tmp_path / "dict.txt"
    path.write_text("雞肉 500 n\n鮭魚 300 n\n去骨 50 v\n魚肉 100 n\n", encoding="utf-8")
    return path


def test_search_mode_also_emits_the_short_words_inside_a_long_one(tmp_path):
    tok = lexical.DictionaryTokenizer(_tiny_dictionary(tmp_path), {"去骨鮭魚肉": 315})
    got = tok("去骨鮭魚肉")
    assert "去骨鮭魚肉" in got
    assert "鮭魚" in got and "去骨" in got


def test_added_words_are_kept_whole(tmp_path):
    tok = lexical.DictionaryTokenizer(_tiny_dictionary(tmp_path), {"無穀": 6944, "凍乾": 7503})
    assert tok("無穀凍乾雞肉") == ["無穀", "凍乾", "雞肉"]


def test_an_added_word_stays_whole_even_when_its_characters_are_common(tmp_path):
    # 無 and 穀 alone are frequent in the base dictionary; the added word must still win.
    # (Not guaranteed: a dictionary word across its edge can still take a character.
    # On real products 85.4% of added words came out whole; weighting them by the
    # dictionary's 99th percentile gave 85.8% and took 30x longer, 2026-12-24.)
    path = tmp_path / "dict.txt"
    path.write_text("無 100000 d\n穀 100000 n\n雞肉 500 n\n", encoding="utf-8")
    tok = lexical.DictionaryTokenizer(path, {"無穀": 1})
    assert tok("無穀") == ["無穀"]


def test_dictionary_tokens_drop_spaces_and_punctuation(tmp_path):
    tok = lexical.DictionaryTokenizer(_tiny_dictionary(tmp_path), {})
    assert tok("雞肉、 鮭魚｜Royal") == ["雞肉", "鮭魚", "royal"]


# ── BM25 ─────────────────────────────────────────────────────────────────


def test_bm25_ranks_the_document_sharing_the_rare_term_first():
    ids = ["F1", "F2", "F3"]
    texts = ["雞肉罐頭", "鮪魚罐頭", "雞肉乾糧"]
    index = lexical.Bm25Index.build(ids, texts, lexical.bigram_tokens)
    hits = index.search("鮪魚", k=3)
    assert hits[0][0] == "F2"
    assert [i for i, _ in hits] == ["F2"]  # no shared token: not returned at all


def test_bm25_returns_nothing_for_a_query_with_no_known_token():
    index = lexical.Bm25Index.build(["F1"], ["雞肉"], lexical.bigram_tokens)
    assert index.search("牛肉", k=5) == []


def test_bm25_index_round_trips_through_disk(tmp_path):
    ids, texts = ["F1", "F2"], ["雞肉罐頭", "鮪魚罐頭"]
    built = lexical.Bm25Index.build(ids, texts, lexical.bigram_tokens)
    built.save(tmp_path / "idx")
    loaded = lexical.Bm25Index.load(tmp_path / "idx", lexical.bigram_tokens)
    assert loaded.search("鮪魚", k=2) == built.search("鮪魚", k=2)

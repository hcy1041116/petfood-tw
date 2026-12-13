"""Profile a snapshot of source ①: row counts, blanks per column, duplicates, diffs."""

import json
import re
from collections import Counter
from pathlib import Path

# The 12 columns the open data API documents (data.gov.tw dataset 93696).
EXPECTED_COLUMNS = (
    "ID",
    "fname",
    "fitem",
    "fsource",
    "fwcn",
    "fmat",
    "fnut",
    "fusage1",
    "fusage2",
    "fusage3",
    "forigin",
    "flegalname",
)
SAMPLE = 10  # how many example ids a report lists


def is_blank(value) -> bool:
    """Missing, empty, or only whitespace (spaces, tabs, line breaks)."""
    return value is None or str(value).strip() == ""


def _page_number(path: Path) -> int:
    numbers = re.findall(r"\d+", path.stem)
    return int(numbers[-1]) if numbers else -1


def load_rows(folder) -> list[dict]:
    """Read every JSON file in `folder` that holds a list, pages in numeric order."""
    rows: list[dict] = []
    for path in sorted(Path(folder).glob("*.json"), key=_page_number):
        data = json.loads(path.read_bytes())
        if isinstance(data, list):
            rows.extend(data)
    return rows


def _ids_sample(ids) -> dict:
    ids = sorted(ids)
    return {"count": len(ids), "sample": ids[:SAMPLE]}


def profile(rows: list[dict]) -> dict:
    id_counts = Counter(r.get("ID") for r in rows)
    seen_columns = Counter(col for r in rows for col in r)
    return {
        "total_rows": len(rows),
        "unique_ids": len(id_counts),
        "duplicate_ids": _ids_sample(i for i, n in id_counts.items() if n > 1),
        "blank_counts": {col: sum(is_blank(r.get(col)) for r in rows) for col in EXPECTED_COLUMNS},
        "unexpected_columns": sorted(c for c in seen_columns if c not in EXPECTED_COLUMNS),
        "missing_columns": {
            col: len(rows) - seen_columns[col]
            for col in EXPECTED_COLUMNS
            if seen_columns[col] < len(rows)
        },
    }


def compare(new_rows: list[dict], old_rows: list[dict]) -> dict:
    """Which food ids were added, removed, or changed between two snapshots."""
    new = {r["ID"]: r for r in new_rows}
    old = {r["ID"]: r for r in old_rows}
    changed = [i for i in new.keys() & old.keys() if new[i] != old[i]]
    by_column = Counter(
        col
        for i in changed
        for col in new[i].keys() | old[i].keys()
        if new[i].get(col) != old[i].get(col)
    )
    return {
        "new_rows": len(new_rows),
        "old_rows": len(old_rows),
        "added": _ids_sample(new.keys() - old.keys()),
        "removed": _ids_sample(old.keys() - new.keys()),
        "changed": {**_ids_sample(changed), "by_column": dict(by_column.most_common())},
    }


def render_markdown(title: str, prof: dict, comparison: dict | None = None) -> str:
    lines = [f"# {title}", ""]
    lines += [
        f"- 總筆數：{prof['total_rows']:,}",
        f"- 不重複的食品編號：{prof['unique_ids']:,}",
        f"- 重複的食品編號：{prof['duplicate_ids']['count']:,} {prof['duplicate_ids']['sample'] or ''}",
        f"- 多出來的欄位：{prof['unexpected_columns'] or '無'}",
        f"- 缺欄位的筆數：{prof['missing_columns'] or '無'}",
        "",
        "## 逐欄空白數",
        "",
        "| 欄位 | 空白筆數 | 比例 |",
        "|---|---:|---:|",
    ]
    total = prof["total_rows"] or 1
    for col, n in prof["blank_counts"].items():
        lines.append(f"| `{col}` | {n:,} | {n / total:.2%} |")
    if comparison:
        c = comparison
        lines += [
            "",
            "## 跟比較對象的差異",
            "",
            f"- 這份 {c['new_rows']:,} 筆，比較對象 {c['old_rows']:,} 筆",
            f"- 新增：{c['added']['count']:,} {c['added']['sample']}",
            f"- 消失：{c['removed']['count']:,} {c['removed']['sample']}",
            f"- 內容改變：{c['changed']['count']:,} {c['changed']['sample']}",
            f"- 改變的欄位：{c['changed']['by_column'] or '無'}",
        ]
    return "\n".join(lines) + "\n"

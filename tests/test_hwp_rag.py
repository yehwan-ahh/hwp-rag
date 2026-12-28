import json
import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from hwp_rag import Chunk, Index, Unit, chunk, find_candidates, find_quote, numbers, parse
from hwp_rag.cli import convert, main
from hwp_rag.parser import _ITALIC, _named_row, add_headings, parse_number, read_grid, restore_symbols

FIXTURES = Path(__file__).parent / "fixtures"
BOTH = pytest.mark.parametrize("suffix", ["hwp", "hwpx"])


def unit(text, kind="text"):
    return Unit(0, kind, text, text.split("\n"), [1])


@BOTH
@pytest.mark.parametrize("name", ["03_colspan_header", "09_footnotes", "10_reading_order"])
def test_keeps_all_text(name, suffix):
    doc = parse(FIXTURES / f"{name}.{suffix}")
    assert doc.status == "ok" and doc.coverage == 1
    assert doc.units and all(u.start for u in doc.units)


@BOTH
def test_numbers_have_merged_header_names(suffix):
    found = numbers(parse(FIXTURES / f"03_colspan_header.{suffix}"))
    assert len(found) == 12
    assert all(n.row and " > " in n.column for n in found)


@BOTH
def test_number_rows_carry_column_names(suffix):
    doc = parse(FIXTURES / f"03_colspan_header.{suffix}")
    text = "\n".join(c.text for c in chunk(doc))
    for n in numbers(doc):
        upper, _, name = n.column.rpartition(" > ")
        assert any(n.row in line and upper in line and f"{name}: {n.raw}" in line for line in text.splitlines())


def test_row_format_does_not_repeat_names():
    lines = ["| 구분 | 구분 | 2023년 | 2023년 | 순이동 |", "| --- | --- | --- | --- | --- |",
             "| 구분 | 구분 | 전입 | 전출 | 순이동 |", "| 서울 | 남 | 1,200 | 1,300 | -100 |",
             "| 서울 | 여 | 1,100 | 1,000 | 100 |"]
    grid = replace(read_grid(lines, []), head=2, label=2)
    assert _named_row(grid, grid.rows[-2], [grid.column(c) for c in range(5)]) == "서울 > 남 | 2023년 [전입: 1,200 | 전출: 1,300] | 순이동: -100"


def test_table_chunk_rows_and_short_heading():
    doc = parse(FIXTURES / "03_colspan_header.hwpx")
    doc.marked = "1. " + "긴 제목 " * 30 + "\n\n" + "본문 " * 300 + "\n\n" + doc.marked
    tables = [c for c in chunk(doc, max_chars=200) if c.kind == "table"]
    assert tables
    for c in tables:
        assert 0 < c.rows < len(c.text.split("\n"))
        assert len(c.text.split("\n")[0]) <= 2 + len("colspan header > ") + 60


COMPARE = """
import sys
from pathlib import Path
from hwp_rag import Index, chunk, numbers, parse
from hwp_rag.parser import _native
print("rust" if _native else "python", file=sys.stderr)
for path in sorted(Path(sys.argv[1]).glob("*.hwp*")):
    doc = parse(path)
    chunks = chunk(doc)
    index = Index(chunks)
    print(path.name, ascii((doc, doc.marked, [(u.text, u.parts, u.numbers) for u in doc.units], chunks, numbers(doc))))
    for query in ("합계 2025년", "지역 인구 서울"):
        print(ascii((index.search(query), index.search_rows(query, 300))))
"""


def test_rust_and_python_give_the_same_result():
    def run(pure: str):
        done = subprocess.run([sys.executable, "-c", COMPARE, str(FIXTURES)], capture_output=True, text=True,
                              env={**os.environ, "HWP_RAG_PURE": pure}, check=True)
        return done.stdout, done.stderr.split()[-1]

    fast, kind = run("")
    if kind != "rust":
        if os.environ.get("HWP_RAG_NEEDS_RUST"):
            pytest.fail("Rust 확장이 설치되지 않음")
        pytest.skip("Rust 확장이 없음")
    slow, kind = run("1")
    assert kind == "python" and fast == slow


def test_search_rows_returns_only_related_rows():
    table = Chunk("[통계]\n지역별 인구\n" + "\n".join(f"{x} | 인구: {i}00 | 세대: {i}0" for i, x in
                  enumerate(["서울", "부산", "대구", "인천", "광주", "대전"], 1)), "a", "", "table", 0, rows=6)
    text = Chunk("[통계]\n이 자료는 매월 발표한다.", "a", "", "text", 1)
    found = Index([table, text]).search_rows("부산 인구", max_chars=45)
    assert found[0].text.startswith("[통계]\n지역별 인구\n부산 | 인구: 200")
    assert sum(len(c.text) for c in found) <= 45
    assert Index([table, text]).search("매월 발표", top=1) == [text]
    assert Index([]).search("부산") == [] and Index([text]).search_rows("없는말") == []


def test_chunk_size():
    doc = parse(FIXTURES / "10_reading_order.hwpx")
    for c in chunk(doc, max_chars=200):
        body = c.text.split("\n", 1)[1]
        assert len(body.replace("\n", "")) <= 200


def test_find_quote_rejects_changed_numbers():
    units = [unit("매출액 100억원 이상인 기업"), unit("신청기간: 3월 2일까지")]
    assert find_quote(units, "매출액 100억원  이상").how == "exact"
    assert find_quote(units, "매출액 200억원 이상") is None


def test_headings_and_candidates():
    units = add_headings([unit("1. 지원대상"), unit("- 도내 소재 기업"), unit("2. 보증 제한 업종"),
                          unit("- 골프장 운영업"), unit("3. 제출서류"), unit("- 사업자등록증")])
    found = {(c.kind, c.unit.text) for c in find_candidates(units)}
    assert ("지원 대상", "- 도내 소재 기업") in found
    assert ("예외/제외 조건", "- 골프장 운영업") in found
    assert not any("사업자등록증" in text for _, text in found)


def test_bullets_are_not_doubled():
    assert restore_symbols("  - ◦ 휴업 중인 기업", [unit("◦ 휴업 중인 기업")]).strip() == "◦ 휴업 중인 기업"
    assert restore_symbols("- 휴업 중인 기업", [unit("□ 휴업 중인 기업")]).strip() == "□ 휴업 중인 기업"


def test_italic_marks_removed_but_footnote_stars_kept():
    assert _ITALIC.sub(r"\1", "| *(안내 문구)* |") == "| (안내 문구) |"
    assert _ITALIC.sub(r"\1", "연체* 등\n* 신용정보*") == "연체* 등\n* 신용정보*"


@pytest.mark.parametrize("text, expected", [("1,234", (1234, "")), ("12.5%", (12.5, "%")), ("△5.6", (-5.6, "")),
                                            ("▲3", (None, "")), ("929(70)", None), ("3~5", None)])
def test_parse_number(text, expected):
    assert parse_number(text) == expected


def test_running_header_reaches_first_chunk():
    doc = parse(FIXTURES / "10_reading_order.hwpx")
    doc.units.append(unit("한국 연구 경진대회 2027", "header"))
    doc.units.append(unit("- 1 -", "header"))
    first = chunk(doc)[0].text
    assert "머리말: 한국 연구 경진대회 2027\n" in first


def test_convert(tmp_path):
    (tmp_path / "broken.hwp").write_bytes(b"not a document")
    out = tmp_path / "out"
    report = convert([str(FIXTURES), str(tmp_path / "broken.hwp")], out, candidates=True)
    assert [r["status"] for r in report].count("ok") == 6 and report[-1]["status"] == "fail"
    rows = [json.loads(x) for x in (out / "chunks.jsonl").read_text(encoding="utf-8").splitlines()]
    assert rows and {"text", "source", "section", "kind", "index"} <= rows[0].keys()
    assert (out / "candidates.csv").exists() and (out / "numbers.csv").exists()


def test_no_documents(tmp_path):
    with pytest.raises(SystemExit):
        main([str(tmp_path)])

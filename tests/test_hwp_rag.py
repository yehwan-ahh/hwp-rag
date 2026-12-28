import json
from pathlib import Path

import pytest

from hwp_rag import Unit, chunk, find_candidates, find_quote, numbers, parse
from hwp_rag.cli import convert, main
from hwp_rag.parser import _ITALIC, add_headings, parse_number, restore_symbols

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
        assert any(n.row in line and f"{n.column}: {n.raw}" in line for line in text.splitlines())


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

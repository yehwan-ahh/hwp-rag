"""명령줄: hwp-rag 문서.hwp 폴더 -o output

본 제품은 한글과컴퓨터의 한글 문서 파일(.hwp) 공개 문서를 참고하여 개발하였습니다.
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from dataclasses import asdict
from pathlib import Path

from . import __version__
from .candidates import find_candidates
from .parser import MAX_CHARS, chunk, find_files, numbers, parse


def _cell(text):
    """엑셀이 원문을 수식으로 실행하지 않게 한다."""
    return "'" + text if isinstance(text, str) and text.lstrip()[:1] in ("=", "+", "-", "@") else text


def convert(inputs: list[str], out: Path, max_chars: int = MAX_CHARS, candidates: bool = False) -> list[dict]:
    """문서들을 바꿔 out에 저장하고, 파일별 결과를 돌려준다."""
    out.mkdir(parents=True, exist_ok=True)
    chunk_rows, unit_rows, number_rows, candidate_rows, report, used = [], [], [], [], [], set()
    for path in find_files(inputs):
        row = {"file": str(path), "status": "fail", "coverage": "", "parser": "", "chunks": 0, "notes": ""}
        report.append(row)
        try:
            doc = parse(path)
            chunks = chunk(doc, max_chars)
        except Exception as error:          # 한 파일이 실패해도 나머지는 계속
            row["notes"] = str(error)
            continue
        name, n = path.name, 2
        while name in used:                 # 다른 폴더의 같은 이름 파일을 구분한다
            name, n = f"{path.stem}_{n}{path.suffix}", n + 1
        used.add(name)
        (out / f"{name}.md").write_text(doc.markdown, encoding="utf-8")
        chunk_rows += [{**asdict(c), "source": name} for c in chunks]
        unit_rows += [{"source": name, "section": u.section, "index": u.index, "start": u.start, "end": u.end,
                       "kind": u.kind, "headings": u.headings, "text": u.text} for u in doc.units]
        number_rows += [[name, x.section, x.table, x.row, x.column, x.raw,
                         "" if x.value is None else x.value, x.unit] for x in numbers(doc)]
        if candidates:
            candidate_rows += [[name, c.kind, " > ".join(c.unit.headings), c.unit.text, c.unit.section,
                                c.unit.start, c.unit.end, c.rule] for c in find_candidates(doc.units)]
        row.update(status=doc.status, parser=doc.parser, chunks=len(chunks), notes=" / ".join(doc.notes),
                   coverage="" if doc.coverage is None else f"{doc.coverage:.1%}")

    def table(name: str, head: list[str], rows: list[list]):
        with open(out / name, "w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(head)
            writer.writerows([_cell(x) for x in r] for r in rows)

    for name, rows in (("chunks.jsonl", chunk_rows), ("units.jsonl", unit_rows)):
        with open(out / name, "w", encoding="utf-8") as stream:
            stream.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
    table("numbers.csv", ["source", "section", "table", "row", "column", "raw", "value", "unit"], number_rows)
    if candidates:
        table("candidates.csv", ["source", "kind", "headings", "text", "section", "start", "end", "rule"], candidate_rows)
    if report:
        table("report.csv", list(report[0]), [list(r.values()) for r in report])
    return report


def main(argv: list[str] | None = None):
    cli = argparse.ArgumentParser(
        prog="hwp-rag", description="HWP/HWPX를 근거를 추적할 수 있는 RAG 데이터로 변환",
        epilog="본 제품은 한글과컴퓨터의 한글 문서 파일(.hwp) 공개 문서를 참고하여 개발하였습니다.")
    cli.add_argument("inputs", nargs="+", help="파일 또는 폴더")
    cli.add_argument("-o", "--out", type=Path, default=Path("output"), help="결과 폴더 (기본: output)")
    cli.add_argument("--max-chars", type=int, default=MAX_CHARS, help=f"청크 최대 글자 수 (기본: {MAX_CHARS})")
    cli.add_argument("--candidates", action="store_true", help="지원 공고문의 대상, 예외, 기간 후보도 찾기")
    cli.add_argument("--version", action="version", version=__version__)
    args = cli.parse_args(argv)
    sys.stdout.reconfigure(errors="replace")        # 콘솔이 표시 못 하는 글자 때문에 멈추지 않게

    report = convert(args.inputs, args.out, args.max_chars, args.candidates)
    if not report:
        cli.error("hwp/hwpx 파일을 찾지 못했습니다")
    for r in report:
        print(f"{r['status']:5} {r['coverage']:>6} {r['parser']:7} {Path(r['file']).name}  {r['notes']}")
    print(f"\n{len(report)}개 문서 -> {args.out.resolve()}")
    if any(r["status"] == "fail" for r in report):
        sys.exit(1)


if __name__ == "__main__":
    main()

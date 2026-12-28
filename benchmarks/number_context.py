"""표의 숫자가 청크로 나뉜 뒤에도 행 이름, 열 이름과 함께 남는지 비교한다.

정답은 어떤 파서도 거치지 않고 HWPX 원본 XML의 칸 위치와 병합 정보에서 직접 만든다.
    python benchmarks/number_context.py            # benchmarks/README.md 참고
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
import urllib.request
import zipfile
from collections import Counter
from math import log
from pathlib import Path
from statistics import median
from xml.etree import ElementTree as ET

HERE = Path(__file__).resolve().parent
SIZE = 800
BUDGET = 2400       # 검색해서 LLM에 넘기는 글자 수
NUMBER = re.compile(r"[△▲+\-−]?\d[\d,]*(?:\.\d+)?%?")
SEP = "\x1f"


# ---------------------------------------------------------------- 문서와 정답

def download() -> list[Path]:
    files = []
    for item in json.loads((HERE / "documents.json").read_text(encoding="utf-8")):
        path = HERE / "files" / item["name"]
        if not path.exists():
            path.parent.mkdir(exist_ok=True)
            with urllib.request.urlopen(item["url"]) as response:
                path.write_bytes(response.read())
        if hashlib.sha256(path.read_bytes()).hexdigest() != item["sha256"]:
            sys.exit(f"파일이 기준과 다릅니다: {path}")
        files.append(path)
    return files


def local(node) -> str:
    return node.tag.rsplit("}", 1)[-1]


def child(node, name):
    return next((c for c in node if local(c) == name), None)


def own_text(node) -> str:
    """칸의 글자. 안에 든 표와 각주는 뺀다."""
    out = []
    for c in node:
        if local(c) == "t":
            out.append("".join(c.itertext()))
        elif local(c) not in ("tbl", "footNote", "endNote"):
            out.append(own_text(c))
    return " ".join(filter(None, out))


def truth(path: Path) -> list[tuple[int, str, str, str]]:
    """(표 번호, 값, 행 이름, 열 이름). 행 이름은 첫 열, 열 이름은 제목 줄을 뺀 첫 행의 칸이다."""
    found, index = [], 0
    with zipfile.ZipFile(path) as archive:
        for name in sorted(n for n in archive.namelist() if re.fullmatch(r"Contents/section\d+\.xml", n)):
            for table in (n for n in ET.fromstring(archive.read(name)).iter() if local(n) == "tbl"):
                index += 1
                grid, cells, cols = {}, [], int(table.get("colCnt"))
                for tc in (c for tr in table if local(tr) == "tr" for c in tr if local(c) == "tc"):
                    at, span = child(tc, "cellAddr"), child(tc, "cellSpan")
                    r, c = int(at.get("rowAddr")), int(at.get("colAddr"))
                    h, w = int(span.get("rowSpan", 1)), int(span.get("colSpan", 1))
                    cell = (r, c, w, " ".join(own_text(tc).split()))
                    cells.append(cell)
                    grid.update({(r + i, c + j): cell for i in range(h) for j in range(w)})
                top = 0
                while grid.get((top, 0), (0, 0, 0))[2] == cols > 1:      # 맨 위에 병합된 제목 줄
                    top += 1
                for r, c, w, text in cells:
                    head, side = grid.get((top, c)), grid.get((r, 0))
                    if r <= top or c == 0 or not NUMBER.fullmatch(text) or not head or not side:
                        continue
                    if head[0] == r or side[1] == c:
                        continue
                    if letters(head[3]) and letters(side[3]):
                        found.append((index, text, side[3], head[3]))
    return found


def letters(text: str) -> bool:
    return bool(re.search(r"[^\W\d_]", text))


# ---------------------------------------------------------------- 비교 대상

def split(markdown: str) -> list[str]:
    from langchain_text_splitters import RecursiveCharacterTextSplitter
    return RecursiveCharacterTextSplitter(chunk_size=SIZE, chunk_overlap=0).split_text(markdown)


def kordoc(path: Path, *options: str) -> str:
    run = subprocess.run(["kordoc", str(path), "--table-format", "gfm", "--silent", *options],
                         capture_output=True, text=True, encoding="utf-8", check=True)
    return run.stdout


def kordoc_chunks(path: Path) -> list[str]:
    out = kordoc(path, "--format", "chunks")
    return [" > ".join(c["breadcrumb"]) + "\n" + c["text"] for c in json.loads(out[out.index("["):])]


def _unhwp(path):
    import unhwp
    return split(unhwp.to_markdown(str(path)))


def _rhwp(path):
    import rhwp
    return split(rhwp.parse(str(path)).to_ir().to_markdown())


def _syhwp(path):
    import syhwp
    return split(syhwp.extract_markdown(str(path)))


def _hwpdown(path):
    import hwpdown
    return split(hwpdown.to_markdown(str(path)))


def _hwp_rag(path):
    from hwp_rag import chunk, parse
    return [c.text for c in chunk(parse(path), SIZE)]


def _hwp_rag_split(path):
    from hwp_rag import parse
    return split(parse(path).markdown)


METHODS = {
    "hwp-rag": _hwp_rag,
    "hwp-rag 마크다운 + 일반 분할": _hwp_rag_split,
    "kordoc 자체 청크": kordoc_chunks,
    "kordoc + 일반 분할": lambda p: split(kordoc(p)),
    "unhwp + 일반 분할": _unhwp,
    "rhwp-python + 일반 분할": _rhwp,
    "syhwp + 일반 분할": _syhwp,
    "hwpdown + 일반 분할": _hwpdown,
}


# ---------------------------------------------------------------- 채점

def rows(chunk: str) -> str:
    """HTML 표도 한 행이 한 줄이 되게 하고, 칸 경계를 SEP로 바꾼다."""
    chunk = re.sub(r"<table.*?</table>", lambda m: m[0].replace("\n", " "), chunk, flags=re.S)
    chunk = re.sub(r"</tr>", "\n", chunk)
    chunk = re.sub(r"<br\s*/?>", " ", chunk)
    return re.sub(r"\\(?=[^\w\s])", "", re.sub(r"</?[a-zA-Z][^>]*>|\|", SEP, chunk))


def key(text: str) -> str:
    return re.sub(r"[\W_]+", "", text)


def prepare(chunk: str) -> tuple[str, str]:
    text = rows(chunk)
    return re.sub(r"[ \t]+", "", text), key(text)


def score(chunks: list[str], answers) -> tuple[list[bool], list[bool]]:
    """(같은 청크에 셋 다 있음, 같은 줄에 셋 다 있음)"""
    texts = [rows(c) for c in chunks]
    prepared = [prepare(c) for c in chunks]
    lines = [(re.sub(r"[ \t]+", "", x), key(x)) for t in texts for x in t.split("\n")]
    together, same_line = [], []
    for _, value, side, head in answers:
        pattern = re.compile(r"(?<![\d.,])" + re.escape(value) + r"(?!\d|[.,]\d)")
        a, b = key(side), key(head)
        hit = lambda pool: any(a in k and b in k and pattern.search(t) for t, k in pool)
        together.append(hit(prepared))
        same_line.append(hit(lines))
    return together, same_line


def bigrams(text: str) -> list[str]:
    return [w[i:i + 2] for w in re.findall(r"[가-힣]+|[A-Za-z]+|\d+", text) for i in range(max(1, len(w) - 1))]


def search(chunks: list[str], answers) -> list[bool]:
    """'행 이름 열 이름'으로 검색(BM25, 두 글자 단위)해 앞에서부터 BUDGET자까지 넘겼을 때, 셋 다 있는 청크가 드는지"""
    prepared = [prepare(c) for c in chunks]
    counts = [Counter(bigrams(c)) for c in chunks]
    sizes = [sum(c.values()) for c in counts]
    average, frequency = sum(sizes) / len(sizes), Counter(w for c in counts for w in c)
    found, cache = [], {}
    for _, value, side, head in answers:
        if (side, head) not in cache:
            points = [0.0] * len(chunks)
            for w in set(bigrams(f"{side} {head}")):
                idf = log(1 + (len(chunks) - frequency[w] + .5) / (frequency[w] + .5))
                for i, c in enumerate(counts):
                    if w in c:
                        points[i] += idf * c[w] * 2.2 / (c[w] + 1.2 * (.25 + .75 * sizes[i] / average))
            picked, used = [], 0
            for i in sorted(range(len(chunks)), key=lambda i: -points[i]):
                room = BUDGET - used
                if room <= 0:
                    break
                # 한도를 넘는 청크는 남은 글자 수만큼만 넘어간다
                part = prepared[i] if len(chunks[i]) <= room else prepare(chunks[i][:room])
                picked.append(part)
                used += len(chunks[i])
            cache[side, head] = picked
        pattern = re.compile(r"(?<![\d.,])" + re.escape(value) + r"(?!\d|[.,]\d)")
        a, b = key(side), key(head)
        found.append(any(a in k and b in k and pattern.search(t) for t, k in cache[side, head]))
    return found


def per_table(hits: list[bool], tables: list) -> float:
    """큰 표 하나가 결과를 좌우하지 않도록 표마다 비율을 내고 평균한다."""
    groups = {}
    for hit, table in zip(hits, tables):
        groups.setdefault(table, []).append(hit)
    return sum(sum(g) / len(g) for g in groups.values()) / len(groups)


def main():
    documents = [(p, truth(p)) for p in download()]
    documents = [(p, t) for p, t in documents if t]
    total = sum(len(t) for _, t in documents)
    print(f"문서 {len(documents)}개, 표 {sum(len({a[0] for a in t}) for _, t in documents)}개, 숫자 {total}개\n")
    tables = [(p.name, a[0]) for p, t in documents for a in t]
    result = {"documents": {p.name: len(t) for p, t in documents}, "numbers": total, "tables": len(set(tables)),
              "methods": {}}
    for name, method in METHODS.items():
        together, line, found, sizes = [], [], [], []
        try:
            for path, answers in documents:
                chunks = method(path)
                a, b = score(chunks, answers)
                together += a
                line += b
                found += search(chunks, answers)
                sizes += map(len, chunks)
        except (ImportError, FileNotFoundError) as error:
            print(f"{name}: 설치되지 않아 건너뜀 ({error})")
            continue
        row = {k: {"numbers": sum(v) / total, "tables": per_table(v, tables)}
               for k, v in (("together", together), ("same_line", line), ("search", found))}
        row.update(chunks=len(sizes), median=median(sizes), max=max(sizes), over_1000=sum(s > 1000 for s in sizes),
                   characters=sum(sizes))
        result["methods"][name] = row
        cells = "  ".join(f"{k} {row[k]['numbers']:.1%}/{row[k]['tables']:.1%}" for k in ("together", "same_line", "search"))
        print(f"{name:24} {cells}  청크 {len(sizes)}개, 중앙값 {row['median']:.0f}, 최대 {row['max']:,}, "
              f"1,000자 초과 {row['over_1000']}, 전체 {row['characters']:,}자")
    (HERE / "results.json").write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()

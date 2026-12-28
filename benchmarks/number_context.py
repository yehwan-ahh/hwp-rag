"""표의 숫자가 청크로 나뉜 뒤에도 행 이름, 열 이름과 함께 남는지 비교한다.

정답은 어떤 파서도 거치지 않고 HWPX 원본 XML의 칸 위치와 병합 정보에서 직접 만든다.
    python benchmarks/number_context.py            # benchmarks/README.md 참고
"""
from __future__ import annotations

import hashlib
import json
import random
import re
import subprocess
import sys
import time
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
SETS = {"statistics": "통계 보도자료", "releases": "그 밖의 보도자료", "mixed": "공개 저장소 문서"}


# ---------------------------------------------------------------- 문서와 정답

def download(only: str | None = None) -> list[Path]:
    """only: SETS 가운데 하나. 없으면 모두"""
    files = []
    for item in json.loads((HERE / "documents.json").read_text(encoding="utf-8")):
        if only and item["set"] != only:
            continue
        path = HERE / "files" / item["sha256"][:8] / item["name"]
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(fetch(item["url"]))
        if hashlib.sha256(path.read_bytes()).hexdigest() != item["sha256"]:
            sys.exit(f"파일이 기준과 다릅니다: {path}")
        files.append(path)
    return files


def fetch(url: str, tries: int = 8) -> bytes:
    for left in reversed(range(tries)):
        try:
            with urllib.request.urlopen(url, timeout=60) as response:
                return response.read()
        except OSError:             # korea.kr은 연결이 자주 끊긴다
            if not left:
                raise
            time.sleep(2)


def local(node) -> str:
    return node.tag.rsplit("}", 1)[-1]


def child(node, name):
    return next((c for c in node if local(c) == name), None)


def own_text(node) -> str:
    """칸의 글자. 안에 든 표, 각주, 메모는 뺀다."""
    out = []
    for c in node:
        if local(c) == "t":
            out.append("".join(c.itertext()))
        elif local(c) not in ("tbl", "footNote", "endNote", "fieldBegin", "hiddenComment"):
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


def titles(path: Path) -> dict[int, str]:
    """표 번호마다 바로 앞에 나온 문단. 표 제목일 때가 많다. 단위나 자료 출처를 적은 줄은 건너뛴다."""
    found, index, last = {}, 0, ""

    def walk(node, take: bool):
        nonlocal index, last
        for c in node:
            if local(c) == "tbl":
                index += 1
                found[index] = last
                walk(c, int(c.get("rowCnt") or 0) <= 1)     # 한 줄짜리 표는 제목 상자로 본다
                continue
            if local(c) == "p" and take:
                text = " ".join(own_text(c).split())
                if len(re.findall(r"[^\W\d_]", text)) >= 4 and not re.match(r"[\W_]*(단위|자료|주\s*[\d:)])", text):
                    last = text[:60]
            walk(c, take)

    with zipfile.ZipFile(path) as archive:
        for name in sorted(n for n in archive.namelist() if re.fullmatch(r"Contents/section\d+\.xml", n)):
            walk(ET.fromstring(archive.read(name)), True)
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


class Ranking:
    """모든 방법에 똑같이 쓰는 검색: 두 글자 단위 BM25"""

    def __init__(self, chunks: list[str]):
        self.chunks, self.postings = chunks, {}
        counts = [Counter(bigrams(c)) for c in chunks]
        average = sum(sum(c.values()) for c in counts) / len(counts)
        for i, c in enumerate(counts):
            size = sum(c.values()) / average
            for word, n in c.items():
                self.postings.setdefault(word, []).append((i, n * 2.2 / (n + 1.2 * (.25 + .75 * size))))
        self.idf = {w: log(1 + (len(chunks) - len(p) + .5) / (len(p) + .5)) for w, p in self.postings.items()}

    def order(self, query: str) -> list[int]:
        points = [0.0] * len(self.chunks)
        for word in set(bigrams(query)):
            for i, value in self.postings.get(word, ()):
                points[i] += self.idf[word] * value
        return sorted(range(len(points)), key=lambda i: -points[i])

    def search(self, query: str) -> list[str]:
        """앞에서부터 BUDGET자까지. 한도를 넘는 청크는 남은 글자 수만큼만 넘긴다."""
        picked, room = [], BUDGET
        for i in self.order(query):
            if room <= 0:
                break
            picked.append(self.chunks[i][:room])
            room -= len(self.chunks[i])
        return picked


def search(retrieve, answers, title: dict[int, str] | None = None) -> list[bool]:
    """'행 이름 열 이름'(title을 주면 앞에 표 제목을 붙임)으로 찾은 글에 값, 행 이름, 열 이름이 한 청크로 드는지"""
    found, cache = [], {}
    for index, value, side, head in answers:
        query = " ".join(filter(None, [(title or {}).get(index), side, head]))
        if query not in cache:
            cache[query] = [prepare(c) for c in retrieve(query)]
        pattern = re.compile(r"(?<![\d.,])" + re.escape(value) + r"(?!\d|[.,]\d)")
        a, b = key(side), key(head)
        found.append(any(a in k and b in k and pattern.search(t) for t, k in cache[query]))
    return found


def per_table(hits: list[bool], tables: list) -> float:
    """큰 표 하나가 결과를 좌우하지 않도록 표마다 비율을 내고 평균한다."""
    groups = {}
    for hit, table in zip(hits, tables):
        groups.setdefault(table, []).append(hit)
    return sum(sum(g) / len(g) for g in groups.values()) / len(groups)


def search_all(chunks: list[list[str]], documents, title) -> tuple[list[bool], list]:
    """묶음의 모든 문서를 색인 하나에 넣고 '표 제목 행 이름 열 이름'으로 찾는다. 다른 문서의 청크도 글자 수를 차지한다."""
    owner = [i for i, c in enumerate(chunks) for _ in c]
    ranking = Ranking([c for d in chunks for c in d])
    hits, tables = [], []
    for i, (path, answers) in enumerate(documents):
        def retrieve(query):
            picked, room = [], BUDGET
            for n in ranking.order(query):
                if room <= 0:
                    break
                if owner[n] == i:
                    picked.append(ranking.chunks[n][:room])
                room -= len(ranking.chunks[n])
            return picked
        sample = random.Random(i).sample(answers, min(len(answers), 150))       # 문서마다 최대 150개
        hits += search(retrieve, sample, title[path])
        tables += [(path, a[0]) for a in sample]
    return hits, tables


def row_index(path):
    """hwp-rag의 Index.search_rows: 표에서 관련된 행만 돌려준다"""
    from hwp_rag import Index, chunk, parse
    index = Index(chunk(parse(path), SIZE))
    return lambda query: [c.text for c in index.search_rows(query, BUDGET)]


def evaluate(documents) -> dict:
    total = sum(len(t) for _, t in documents)
    tables = [(p, a[0]) for p, t in documents for a in t]
    print(f"문서 {len(documents)}개, 표 {len(set(tables))}개, 숫자 {total}개")
    title = {p: titles(p) for p, _ in documents}
    both = lambda hits: {"numbers": sum(hits) / total, "tables": per_table(hits, tables)}
    show = lambda row: "  ".join(f"{k} {v['numbers']:.1%}/{v['tables']:.1%}" for k, v in row.items() if isinstance(v, dict))
    methods = {}
    for name, method in METHODS.items():
        together, line, plain, titled, sizes, every = [], [], [], [], [], []
        try:
            for path, answers in documents:
                chunks = method(path)
                a, b = score(chunks, answers)
                retrieve = Ranking(chunks).search
                together += a
                line += b
                plain += search(retrieve, answers)
                titled += search(retrieve, answers, title[path])
                sizes += map(len, chunks)
                every.append(chunks)
        except (ImportError, FileNotFoundError) as error:
            print(f"{name}: 설치되지 않아 건너뜀 ({error})")
            continue
        row = methods[name] = {"together": both(together), "same_line": both(line),
                               "search": both(plain), "search_title": both(titled)}
        hits, sampled = search_all(every, documents, title)
        row["search_all"] = {"numbers": sum(hits) / len(hits), "tables": per_table(hits, sampled)}
        row.update(chunks=len(sizes), median=median(sizes), max=max(sizes), over_1000=sum(s > 1000 for s in sizes),
                   characters=sum(sizes))
        print(f"{name:24} {show(row)}  청크 {len(sizes)}개, 최대 {row['max']:,}, 전체 {row['characters']:,}자", flush=True)
    plain, titled = [], []
    for path, answers in documents:
        retrieve = row_index(path)
        plain += search(retrieve, answers)
        titled += search(retrieve, answers, title[path])
    methods["hwp-rag + search_rows"] = {"search": both(plain), "search_title": both(titled)}
    print(f"{'hwp-rag + search_rows':24} {show(methods['hwp-rag + search_rows'])}\n")
    return {"documents": {f"{p.parent.name}/{p.name}": len(t) for p, t in documents}, "numbers": total, "tables": len(set(tables)),
            "methods": methods}


def main():
    result = {}
    for kind in SETS:
        documents = [(p, truth(p)) for p in download(kind)]
        print(kind, end=": ")
        result[kind] = evaluate([(p, t) for p, t in documents if t])
    (HERE / "results.json").write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()

"""변환 속도와 검색 속도를 잰다. number_context.py와 같은 문서, 같은 청크, 같은 질문을 쓴다.

변환: 문서 전체를 읽어 청크로 만드는 시간. 라이브러리를 불러오는 시간은 빼고 한 프로세스에서 반복한다.
검색: 모든 문서의 청크를 색인 하나에 넣고 '행 이름 열 이름'으로 순위를 매기는 시간. 색인을 만드는 시간은 뺀다.
"""
from __future__ import annotations

import json
import platform
import shutil
import subprocess
from collections import Counter, defaultdict
from heapq import nlargest
from math import log
from pathlib import Path
from statistics import median
from time import perf_counter

from number_context import HERE, METHODS, bigrams, download, split, truth

REPEAT = 5
SKIP = "hwp-rag 마크다운 + 일반 분할"


class Index:
    """역색인 BM25 (두 글자 단위)"""

    def __init__(self, chunks: list[str]):
        self.postings = defaultdict(list)
        counts = [Counter(bigrams(c)) for c in chunks]
        average = sum(sum(c.values()) for c in counts) / len(counts)
        for i, c in enumerate(counts):
            size = sum(c.values()) / average
            for word, n in c.items():
                self.postings[word].append((i, n * 2.2 / (n + 1.2 * (.25 + .75 * size))))
        self.idf = {w: log(1 + (len(chunks) - len(p) + .5) / (len(p) + .5)) for w, p in self.postings.items()}

    def search(self, query: str, top: int = 10) -> list[int]:
        points = defaultdict(float)
        for word in set(bigrams(query)):
            weight = self.idf.get(word, 0)
            for i, value in self.postings.get(word, ()):
                points[i] += weight * value
        return nlargest(top, points, key=points.get)


def timed(run) -> float:
    start = perf_counter()
    run()
    return (perf_counter() - start) * 1000


def kordoc_times(files: list[Path]) -> dict:
    """설치된 kordoc 명령의 위치에서 라이브러리를 찾아 Node 안에서 잰다."""
    root = Path(shutil.which("kordoc")).resolve().parents[1]
    run = subprocess.run(["node", str(HERE / "speed_kordoc.mjs"), str(root), str(REPEAT), *map(str, files)],
                         capture_output=True, text=True, encoding="utf-8", check=True)
    return json.loads(run.stdout.strip().splitlines()[-1])


def main():
    files = [p for p in download() if truth(p)]
    queries = sorted({f"{side} {head}" for p in files for _, _, side, head in truth(p)})[::4]      # 네 개마다 하나
    print(f"문서 {len(files)}개, 질문 {len(queries)}개, 반복 {REPEAT}회의 중앙값\n")
    result, node = {}, None
    for name, method in METHODS.items():
        if name == SKIP:
            continue
        try:
            chunks = [c for p in files for c in method(p)]
            if name.startswith("kordoc"):
                node = node or kordoc_times(files)
                times = node["chunks"]
                if name.endswith("일반 분할"):
                    texts = [_kordoc_markdown(p) for p in files]
                    cut = [timed(lambda: [split(t) for t in texts]) for _ in range(REPEAT)]
                    times = [a + b for a, b in zip(node["markdown"], cut)]
                elif node["count"] != len(chunks):
                    raise RuntimeError("Node에서 잰 청크 수가 명령줄 결과와 다릅니다")
            else:
                times = [timed(lambda: [method(p) for p in files]) for _ in range(REPEAT)]
        except (ImportError, FileNotFoundError) as error:
            print(f"{name}: 설치되지 않아 건너뜀 ({error})")
            continue
        index = Index(chunks)
        for q in queries:                       # 준비 운동
            index.search(q)
        rounds = [timed(lambda: [index.search(q) for q in queries]) / len(queries) for _ in range(REPEAT)]
        result[name] = {"convert_ms_per_document": median(times) / len(files), "search_ms_per_query": median(rounds),
                        "search_range": [min(rounds), max(rounds)], "convert_range": [min(times) / len(files), max(times) / len(files)],
                        "chunks": len(chunks)}
        r = result[name]
        print(f"{name:22} 변환 {r['convert_ms_per_document']:7.1f} ms/문서   검색 {r['search_ms_per_query']:.3f} ms/질문"
              f" ({rounds and min(rounds):.3f}~{max(rounds):.3f})   청크 {len(chunks)}개")
    # hwp-rag에 든 검색기(Rust). 청크가 달라서 생기는 차이를 볼 수 있게 kordoc 청크도 같은 검색기에 넣는다.
    from hwp_rag import Chunk, Index as Builtin, chunk, parse
    ours = Builtin([c for p in files for c in chunk(parse(p))])
    runs = {"hwp-rag + 내장 search": lambda q: ours.search(q, 10),
            "hwp-rag + 내장 search_rows": lambda q: ours.search_rows(q, 2400)}
    if node:
        theirs = Builtin([Chunk(t, "", "", "text", 0) for p in files for t in METHODS["kordoc 자체 청크"](p)])
        runs["kordoc 청크 + hwp-rag 내장 search"] = lambda q: theirs.search(q, 10)
    for name, run in runs.items():
        rounds = [timed(lambda: [run(q) for q in queries]) / len(queries) for _ in range(REPEAT)]
        result[name] = {"search_ms_per_query": median(rounds), "search_range": [min(rounds), max(rounds)]}
        print(f"{name:32} 검색 {median(rounds):.3f} ms/질문")
    machine = f"{platform.system()} {platform.machine()}, Python {platform.python_version()}"
    (HERE / "speed.json").write_text(json.dumps({"machine": machine, "documents": len(files), "queries": len(queries),
                                                 "repeat": REPEAT, "methods": result}, ensure_ascii=False, indent=1),
                                     encoding="utf-8")


def _kordoc_markdown(path: Path) -> str:
    from number_context import kordoc
    return kordoc(path)


if __name__ == "__main__":
    main()

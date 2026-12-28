"""청크 검색: 두 글자 단위 BM25. 형태소 분석기 없이 조사와 띄어쓰기 차이를 견딘다.

본 제품은 한글과컴퓨터의 한글 문서 파일(.hwp) 공개 문서를 참고하여 개발하였습니다.
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import replace
from math import log

from .parser import Chunk, _native

K, B = 1.2, 0.75


def _terms(text: str) -> list[str]:
    return [w[i:i + 2] for w in re.findall(r"[가-힣]+|[a-z]+|\d+", text.lower()) for i in range(max(1, len(w) - 1))]


class _BM25:
    def __init__(self, texts: list[str]):
        self.sizes, self.found = [], {}
        for i, text in enumerate(texts):
            counts = Counter(_terms(text))
            self.sizes.append(sum(counts.values()))
            for term, count in counts.items():
                self.found.setdefault(term, []).append((i, count))
        self.average = sum(self.sizes) / len(self.sizes) if self.sizes else 0

    def scores(self, query: str) -> list[float]:
        points = [0.0] * len(self.sizes)
        for term in dict.fromkeys(_terms(query)):
            hits = self.found.get(term, [])
            weight = log(1 + (len(points) - len(hits) + .5) / (len(hits) + .5))
            for i, count in hits:
                points[i] += weight * count * (K + 1) / (count + K * (1 - B + B * self.sizes[i] / self.average))
        return points


def _ranked(points: list[float]) -> list[int]:
    return sorted((i for i, x in enumerate(points) if x > 0), key=lambda i: -points[i])


class _Index:
    """Rust 확장이 없을 때 쓰는 색인"""

    def __init__(self, chunks: list[str], parts: list[tuple[int, str, str]]):
        self.parts, self.whole = parts, _BM25(chunks)
        self.part = _BM25([f"{head}\n{body}" for _, head, body in parts])

    def chunks(self, query: str, top: int) -> list[int]:
        return _ranked(self.whole.scores(query))[:top]

    def rows(self, query: str, max_chars: int) -> list[tuple[int, list[int]]]:
        whole = self.whole.scores(query)
        picked: dict[int, list[int]] = {}
        used = 0
        for n in _ranked([x + whole[p[0]] for x, p in zip(self.part.scores(query), self.parts)]):
            i, head, body = self.parts[n]
            size = len(body) + 1 + (0 if i in picked else len(head))
            if used + size > max_chars:
                if used * 5 > max_chars * 4:
                    break
                continue
            picked.setdefault(i, []).append(n)
            used += size
        return [(i, sorted(rows)) for i, rows in picked.items()]


class Index:
    """청크를 넣어 두고 질문과 가까운 것을 찾는다. 여러 문서의 청크를 함께 넣어도 된다."""

    def __init__(self, chunks: list[Chunk]):
        self._chunks = list(chunks)
        self._parts: list[tuple[int, str, str]] = []        # (청크 번호, 머리 부분, 본문이나 행 하나)
        for i, c in enumerate(self._chunks):
            lines = c.text.split("\n")
            cut = len(lines) - c.rows if c.rows else 1
            head = "\n".join(lines[:cut])
            self._parts += [(i, head, row) for row in (lines[cut:] if c.rows else ["\n".join(lines[1:])])]
        self._index = (_native.Index if _native else _Index)([c.text for c in self._chunks], self._parts)

    def search(self, query: str, top: int = 5) -> list[Chunk]:
        """가까운 순서로 청크를 top개까지 돌려준다."""
        return [self._chunks[i] for i in self._index.chunks(query, top)]

    def search_rows(self, query: str, max_chars: int = 2400) -> list[Chunk]:
        """표 숫자를 묻는 질문용. 표는 관련된 행만, 본문은 청크째 골라 모두 합쳐 max_chars자 안에서 돌려준다.

        행마다 열 이름이 붙어 있어 일부 행만 넘겨도 뜻이 남고, 같은 글자 수에 더 많은 표를 담을 수 있다.
        짧은 행이 앞서기 쉬우므로, 본문 내용을 찾을 때는 search가 낫다.
        """
        found = []
        for i, numbers in self._index.rows(query, max_chars):
            c = self._chunks[i]
            text = "\n".join([self._parts[numbers[0]][1], *(self._parts[n][2] for n in numbers)])
            found.append(replace(c, text=text, rows=len(numbers) if c.rows else 0))
        return found

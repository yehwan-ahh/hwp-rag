"""표 숫자를 묻는 질문에서 관련된 행만 골라낸다.

본 제품은 한글과컴퓨터의 한글 문서 파일(.hwp) 공개 문서를 참고하여 개발하였습니다.
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import replace
from math import log

from .parser import Chunk

K, B = 1.2, 0.75


def _terms(text: str) -> list[str]:
    """형태소 분석기 없이 조사와 띄어쓰기 차이를 견디도록 두 글자씩 자른다."""
    return [w[i:i + 2] for w in re.findall(r"[가-힣]+|[A-Za-z]+|\d+", text.lower()) for i in range(max(1, len(w) - 1))]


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
        for term in set(_terms(query)):
            hits = self.found.get(term, [])
            weight = log(1 + (len(points) - len(hits) + .5) / (len(hits) + .5))
            for i, count in hits:
                points[i] += weight * count * (K + 1) / (count + K * (1 - B + B * self.sizes[i] / self.average))
        return points


class TableIndex:
    """표는 관련된 행만, 본문은 청크째 돌려주는 BM25 검색. 표 숫자를 묻는 질문에 쓴다.

    행마다 열 이름이 붙어 있어 일부 행만 넘겨도 뜻이 남고, 같은 글자 수에 더 많은 표를 담을 수 있다.
    짧은 행이 앞서기 쉬우므로, 여러 문서에서 본문 내용을 찾을 때는 청크를 그대로 검색하는 편이 낫다.
    """

    def __init__(self, chunks: list[Chunk]):
        self.chunks = list(chunks)
        self.parts: list[tuple[int, str, str]] = []         # (청크 번호, 머리 부분, 본문이나 행 하나)
        for i, c in enumerate(self.chunks):
            lines = c.text.split("\n")
            cut = len(lines) - c.rows if c.rows else 1
            head = "\n".join(lines[:cut])
            self.parts += [(i, head, row) for row in (lines[cut:] if c.rows else ["\n".join(lines[1:])])]
        self._whole = _BM25([c.text for c in self.chunks])
        self._part = _BM25([f"{head}\n{body}" for _, head, body in self.parts])

    def search(self, query: str, max_chars: int = 2400) -> list[Chunk]:
        """관련 있는 순서로, 모두 합쳐 max_chars자를 넘지 않게 돌려준다."""
        whole = self._whole.scores(query)
        points = [x + whole[part[0]] for x, part in zip(self._part.scores(query), self.parts)]
        picked: dict[int, list[int]] = {}
        used = 0
        for n in sorted(range(len(points)), key=lambda n: -points[n]):
            if points[n] <= 0:
                break
            i, head, body = self.parts[n]
            size = len(body) + 1 + (0 if i in picked else len(head))
            if used + size > max_chars:
                if used > max_chars * 0.8:
                    break
                continue
            picked.setdefault(i, []).append(n)
            used += size
        result = []
        for i, numbers in picked.items():
            c = self.chunks[i]
            text = "\n".join([self.parts[numbers[0]][1], *(self.parts[n][2] for n in sorted(numbers))])
            result.append(replace(c, text=text, rows=len(numbers) if c.rows else 0))
        return result

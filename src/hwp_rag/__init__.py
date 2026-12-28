"""HWP/HWPX 문서를 근거를 추적할 수 있는 RAG 데이터로 바꾼다.

본 제품은 한글과컴퓨터의 한글 문서 파일(.hwp) 공개 문서를 참고하여 개발하였습니다.
"""
from .candidates import Candidate, find_candidates
from .parser import (Chunk, Match, Number, ParsedDoc, Unit, chunk, find_quote, numbers, parse,
                     source_units, to_langchain)
from .search import TableIndex

__version__ = "0.2.0"
__all__ = ["Candidate", "Chunk", "Match", "Number", "ParsedDoc", "TableIndex", "Unit", "chunk", "find_candidates",
           "find_quote", "numbers", "parse", "source_units", "to_langchain"]

"""지원 공고문에서 지원 대상, 예외 조건, 신청기간이 적힌 원문 단위의 후보를 찾는다.

규칙만 쓰는 1차 수집용이다. 빠뜨리지 않는 쪽에 맞췄으므로 사람이나 LLM의 확인이 필요하다.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from .parser import Unit

TARGET, EXCLUDE, PERIOD = "지원 대상", "예외/제외 조건", "신청기간/상태"

_ACT = r"(?:지원|신청|사업|모집|참여|참가|선정|입점|접수)"
_NEGATIVE = r"(?:제외|제한|불가)"
# 본문에 있으면 후보로 붙이는 말. 공백을 지우고 비교한다.
_KEYWORDS = {
    TARGET: re.compile(rf"{_ACT}(?:대상|자격|요건|조건)|자격요건"),
    EXCLUDE: re.compile(rf"{_ACT}{_NEGATIVE}|대상{_NEGATIVE}|{_NEGATIVE}(?:대상|조건|사항|업종)|예외|부적격|탈락|허위(?:기재|사실)"),
    PERIOD: re.compile(r"(?:신청|접수|모집|공고)(?:기간|일정|마감)|(?:예산|한도)소진|(?:상시|수시)(?:모집|접수)|선착순"),
}
_EXCEPTION = re.compile(r"제외|불가|제한(?!없)|취소|체납|채무불이행|휴[·ㆍ]?폐업|부도|한하여|한해|"
                        r"(?:^|[※*(\-‧·])(?:단|다만)[,，]|없는경우|해당하지않|재지원|중복(?:지원|신청|수혜)")
# 제목에 있으면 그 아래 내용을 모두 후보로 붙이는 말
_HEAD_EXCLUDE = re.compile(r"제외|제한|불가|결격|부적격|(?:유의|주의|준수|의무)사항")
_HEAD_TARGET = re.compile(r"대상|자격|요건|(?:신청|지원|참가|참여|모집|선정)조건|모집(?:부문|분야)")
_HEAD_PERIOD = re.compile(r"(?:신청|접수|모집|공고|참가|응모)[가-힣]{0,4}(?:기간|일정|기한|마감)|^기간$")
_NOT_TARGET = re.compile(rf"[가-힣]{{0,4}}{_NEGATIVE}[가-힣]{{0,2}}(?:대상|요건|자격|조건)|(?:평가|심사)대상|대상자?(?:선정|평가|발표)")
# 이런 제목을 만나면 더 바깥 제목을 물려받지 않는다
_HEAD_OTHER = re.compile(r"지원(?:내용|규모|혜택)|사업(?:내용|목적|기간)|(?:제출|구비|신청|첨부)서류|(?:신청|접수|제출)방법|"
                         r"(?:선정|추진)절차|(?:심사|평가|선정)(?:방법|기준)|문의|개인정보|신청서|동의서|서약서|계획서")
_LEAD = re.compile(r"^[^\w(\[<【「]*(?:[\dⅠ-Ⅻ①-⑳가-하]{1,2}[.)]|\d(?=[가-힣])|[Ⅰ-Ⅻ①-⑳])?[^\w(\[<【「]*")


@dataclass
class Candidate:
    kind: str           # 지원 대상 | 예외/제외 조건 | 신청기간/상태
    rule: str           # keyword: 본문 단어 / heading_path: 상위 제목 / exception_text: 예외 표현
    unit: Unit          # 원문 단위 (글자, 문단 번호, 상위 제목)


def _compact(text: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))


def _heading_name(text: str) -> str:
    """긴 문장에서 제목 노릇을 하는 부분만: '□ (지원대상) 도내 기업' -> '지원대상'"""
    text = _LEAD.sub("", _compact(text))
    if found := re.match(r"[(\[<【「]([^)\]>】」]{2,20})[)\]>】」]", text):
        return found[1]
    if found := re.match(r"([^:]{2,20}):", text):
        return found[1]
    return text if len(text) <= 25 else ""


def _heading_kinds(name: str) -> set[str]:
    kinds = set()
    if _HEAD_EXCLUDE.search(name):
        kinds.add(EXCLUDE)
    if _HEAD_TARGET.search(_NOT_TARGET.sub("", name)):
        kinds.add(TARGET)
    if _HEAD_PERIOD.search(name):
        kinds.add(PERIOD)
    return kinds


def _inherited(unit: Unit) -> set[str]:
    """안쪽 제목부터 바깥으로 올라가며 처음 만나는 조건 제목의 종류"""
    names = [_heading_name(t) for t in reversed(unit.headings)]
    own = _heading_name(unit.text)
    if len(own) <= 12:                      # 짧은 본문 문장을 제목으로 보지 않도록
        names.insert(0, own)
    for i, name in enumerate(names):
        if kinds := _heading_kinds(name):
            # '제한요건 > 정보공개대상'처럼 제외 제목 안에 있으면 지원 대상이 아니다
            if kinds == {TARGET} and any(_heading_kinds(n) == {EXCLUDE} for n in names[i + 1:]):
                return {EXCLUDE}
            return kinds
        if _HEAD_OTHER.search(name):
            break
    return set()


def find_candidates(units: list[Unit]) -> list[Candidate]:
    found = []
    for unit in units:
        text = _compact(unit.text)
        rules = {kind: "keyword" for kind, words in _KEYWORDS.items() if words.search(text)}
        if _EXCEPTION.search(text):
            rules.setdefault(EXCLUDE, "exception_text")
        for kind in sorted(_inherited(unit)):
            rules.setdefault(kind, "heading_path")
        found += [Candidate(kind, rule, unit) for kind, rule in rules.items()]
    return found

"""HWP / HWPX 문서를 읽어 원문 단위, 마크다운, 청크, 표 숫자를 만든다.

본 제품은 한글과컴퓨터의 한글 문서 파일(.hwp) 공개 문서를 참고하여 개발하였습니다.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import unicodedata
import zipfile
import zlib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from html.parser import HTMLParser
from itertools import groupby
from pathlib import Path
from xml.etree import ElementTree as ET

import olefile
import unhwp

try:        # 무거운 부분을 맡는 Rust 확장. 없으면 아래 파이썬 코드가 같은 일을 한다.
    if os.environ.get("HWP_RAG_PURE"):
        raise ImportError
    from . import _native
except ImportError:
    _native = None

PASS_COVERAGE = 0.95    # 원본 글자 보존율이 이보다 낮으면 보조 파서로 재시도
MAX_CHARS = 800         # 청크 최대 글자 수 (제목 경로 제외)
TABLE_CHARS = 600       # 숫자 표 청크의 최대 글자 수
TITLE_CHARS = 60        # 표 청크 앞에 붙이는 제목의 최대 글자 수
NAME_CHARS = 20         # 청크 앞에 붙이는 문서 이름의 최대 글자 수
MIN_CHARS = 150         # 이보다 짧은 조각은 이웃 조각과 합친다
SUFFIXES = {".hwp", ".hwpx"}
# 한글 전용 문자(PUA)는 한글 밖에서 빈칸이나 네모로 보인다. 화면 모양이 확인된 기호만 표준 문자로 바꾼다.
SYMBOLS = str.maketrans({
    "\uf06d": "●", "\uf09f": "•", "\uf0a7": "▪", "\U000f03c5": "□", "\U000f02fc": "►",
    "\U000f0854": "《", "\U000f0855": "》",
    **{chr(0xF02B1 + i): chr(0x2460 + i) for i in range(9)},      # 네모 숫자 1~9 -> ①~⑨
})
_SYMBOL = re.compile("[" + "".join(map(chr, SYMBOLS)) + "]")
AUTO = "\u2063"          # 자동 번호의 내부 표시. 파서가 번호를 생략할 수 있어 보존율 계산에서 뺀다
MERGED = "\u2060"        # 병합으로 채워진 칸의 내부 표시 (보이지 않는 문자, 저장할 때 제거)


def _standard(text: str) -> str:
    return text.translate(SYMBOLS) if _SYMBOL.search(text) else text        # 대부분 바꿀 것이 없다


@dataclass
class Unit:
    """원문 그대로의 한 덩어리: 문단 하나 또는 표 하나(칸을 읽는 순서로 이어 붙임)"""
    section: int                # 0부터
    kind: str                   # text | table | note | header
    text: str
    parts: list[str] = field(default_factory=list, repr=False)      # 표의 칸별 문단
    numbers: list[int] = field(default_factory=list, repr=False)    # parts 각각의 원본 문단 번호
    index: int = 0
    headings: list[str] = field(default_factory=list)               # 상위 제목 (바깥쪽부터)

    # 구역마다 1부터 센 원본 문단 번호. 빈 문단과 표 안 문단도 센다. (알 수 없으면 0)
    @property
    def start(self) -> int:
        return min(self.numbers, default=0)

    @property
    def end(self) -> int:
        return max(self.numbers, default=0)


@dataclass
class ParsedDoc:
    source: str
    parser: str
    marked: str = field(repr=False)     # 병합 표시가 들어 있는 마크다운
    coverage: float | None              # 0~1, 원본에 비교할 글자가 없으면 None
    images: int = 0
    notes: list[str] = field(default_factory=list)
    units: list[Unit] = field(default_factory=list, repr=False)

    @property
    def markdown(self) -> str:
        return _standard(self.marked.replace(MERGED, ""))

    @property
    def status(self) -> str:
        if self.coverage is None and not self.images:
            return "empty"
        return "ok" if (self.coverage or 0) >= PASS_COVERAGE else "check"


@dataclass
class Chunk:
    text: str                   # 임베딩/검색에 넣을 텍스트 (문서명과 제목 포함)
    source: str
    section: str
    kind: str                   # text | table
    index: int
    rows: int = 0               # 표 청크일 때 text 끝에서부터 몇 줄이 표의 행인지


# ---------------------------------------------------------------- 1. 파서

def _read_unhwp(path: Path) -> tuple[str, int]:
    def render(mode: str) -> tuple[str, int]:
        options = unhwp.RenderOptions(table_fallback=mode, escape_special_chars=False)
        with unhwp.parse(path, render_options=options) as result:
            if result.is_distribution:
                raise ValueError("배포용 문서라 본문이 암호화되어 있음")
            return result.markdown, result.image_count

    # repeat: 병합 셀의 값을 모든 칸에 채워, 행 하나만 떼어 읽어도 뜻이 통하게 함
    with ThreadPoolExecutor(1) as pool:
        plain = pool.submit(render, "markdown")
        repeated, images = render("repeat")
        return mark_merged(plain.result()[0], repeated), images


def _read_kordoc(path: Path) -> tuple[str, int]:
    exe = shutil.which("kordoc")
    if not exe:
        raise RuntimeError("kordoc 미설치 (npm install -g kordoc)")
    with tempfile.TemporaryDirectory() as tmp:
        # 파일명에 &, % 등이 있으면 Windows 명령줄에서 깨지므로 단순한 이름으로 복사해 넘긴다
        out, copy = Path(tmp) / "out.md", "in" + path.suffix.lower()
        shutil.copyfile(path, Path(tmp) / copy)
        run = subprocess.run([exe, copy, "-o", out.name], cwd=tmp,
                             capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=180)
        if not out.exists():
            lines = (run.stderr or run.stdout).strip().splitlines()
            raise RuntimeError(lines[-1] if lines else "kordoc 변환 실패")
        markdown = re.sub(r"\\([~*_#\[\]()<>.`+\-])", r"\1", out.read_text(encoding="utf-8"))
    return html_tables_to_markdown(markdown), len(_IMAGE.findall(markdown))


READERS = [("unhwp", _read_unhwp), ("kordoc", _read_kordoc)]


def parse(path: str | Path) -> ParsedDoc:
    """기본 파서로 읽고, 실패하거나 보존율이 낮으면 보조 파서와 비교해 나은 쪽을 고른다."""
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(path)
    with ThreadPoolExecutor(1) as pool:     # 기본 파서와 원본 읽기를 동시에
        first = pool.submit(READERS[0][1], path)
        units = _read_units(path)
    reference = _reference([p for u in units if u.kind != "header" for p in u.parts]) or preview_pieces(path)
    best, notes = None, []
    for name, reader in READERS:
        try:
            markdown, images = first.result() if reader is READERS[0][1] else reader(path)
        except Exception as error:      # 파서마다 예외 종류가 달라 모두 기록하고 다음으로
            notes.append(f"{name}: " + re.sub(r"^Failed to parse .*?\.hwpx?: ", "", str(error)))
            continue
        doc = ParsedDoc(path.name, name, markdown.strip() + "\n",
                        coverage(reference, markdown), images)
        if best is None or (doc.coverage or 0) > (best.coverage or 0):
            best = doc
        if best.status == "ok" or not reference:
            break
        notes.append(f"{name}: 보존율 {doc.coverage:.1%}")
    if best is None:
        raise RuntimeError(" / ".join(notes))
    if not reference:
        notes.append("본문 글자 없음 (빈 문서이거나 이미지로만 된 문서)")
    if best.images:
        notes.append(f"이미지 {best.images}개: 안의 글자는 추출되지 않음")
    best.notes = notes
    best.marked = restore_symbols(best.marked, units)
    best.units = add_numbers(_standard_symbols(units), best.markdown) or markdown_units(best.marked)
    return best


# ---------------------------------------------------------------- 2. 보존율

_IMAGE = re.compile(r"!\[[^\]\n]*\]\([^)\n]*\)")
_TAG = re.compile(r"</?[A-Za-z][^<>]*>")
_ITALIC = re.compile(r"(?<![\w*\\])\*(?=[^\s*])([^*\n]*[^\s*])\*(?![\w*])")    # '연체* 등'의 별표는 그대로 둔다


def _norm(text: str) -> str:
    return re.sub(r"[\W_]+", "", text)


def _reference(parts: list[str]) -> list[str]:
    """보존율을 잴 원본 문단. 파서가 생략할 수 있는 자동 번호와 두 글자보다 짧은 문단은 뺀다."""
    return [p for p in (_norm(re.sub(f"{AUTO}.*?{AUTO}", "", x)) for x in parts) if len(p) >= 2]


def coverage(reference: list[str], markdown: str) -> float | None:
    """원본 문단 중 결과에 그대로 들어 있는 비율 (글자 수로 가중)"""
    if not reference:
        return None
    output = _norm(_TAG.sub("", _IMAGE.sub("", markdown)))
    total = sum(map(len, reference))
    return sum(len(p) for p in reference if p in output) / total


# ---------------------------------------------------------------- 3. 원문 단위

def source_units(path: str | Path) -> list[Unit]:
    """파서를 거치지 않고 원본 파일에서 직접 꺼낸 원문. 암호, 배포용, 손상 파일이면 빈 목록."""
    return _standard_symbols(_read_units(path))


def _standard_symbols(units: list[Unit]) -> list[Unit]:
    for unit in units:
        unit.text = _standard(unit.text)
        unit.parts = [_standard(p) for p in unit.parts]
        unit.headings = [_standard(t) for t in unit.headings]
    return units


def _read_units(path: str | Path) -> list[Unit]:
    """한글 전용 문자를 바꾸지 않은 원문. 네모 숫자로 제목 단계를 구분하는 데 필요하다."""
    try:
        read = _hwpx_units if zipfile.is_zipfile(path) else _hwp_units
        units = [u for u in read(path) if u.text.strip()]
    except Exception:
        return []
    for i, unit in enumerate(units):
        unit.index = i
    return add_headings(units)


# 한글 공고문의 줄머리 기호. 같은 종류끼리 같은 단계로 본다.
_MARKERS = [("장", r"제\s*\d+\s*[편장]"), ("절", r"제\s*\d+\s*절"), ("조", r"제\s*\d+\s*조(?!\s*제)"),
            ("Ⅰ", r"[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ]"), ("▣", "[\U000F02B1-\U000F02B9]"),     # 뒤의 것은 네모 숫자
            ("1.", r"\d{1,2}\.(?!\s*\d)"), ("1)", r"\(?\d{1,2}\)"),
            ("가.", r"[가나다라마바사아자차카타파하]\."), ("가)", r"\(?[가나다라마바사아자차카타파하]\)"),
            ("①", r"[①-⑳]"), ("❶", r"[❶-❿➊-➓]"), ("[]", r"[\[【〔]"), ("<>", r"[<〈《]"),
            ("□", r"[□■]"), ("○", r"[○●ㅇ❍]"), ("◦", r"[◦∘•∙·▪▫]"), ("◇", r"[◇◆◈▶▷►☞]"), ("-", r"[-–―]\s")]
_MARKER = re.compile("|".join(f"(?P<m{i}>{p})" for i, (_, p) in enumerate(_MARKERS)))
_TOP = {"장", "Ⅰ", "box"}
_ATTACHED = re.compile(r"\s*[\[<【(]?\s*(붙임|별첨|별지|별표|첨부|참고|서식)\s*[\d\s제\]>】):.-]")


def add_headings(units: list[Unit]) -> list[Unit]:
    """줄머리 기호의 종류로 단계를 추정해 각 단위에 상위 제목을 붙인다. 원문(text)은 바꾸지 않는다."""
    stack: list[tuple[str, str]] = []       # (기호 종류, 제목)
    section = None
    for unit in units:
        if unit.kind in ("note", "header"):
            continue
        if unit.section != section:
            section, stack = unit.section, []
        text = " ".join(unit.text.split())
        if unit.kind == "table" and not (len(unit.parts) <= 3 and len(text) <= 40):
            unit.headings = [title for _, title in stack]
            continue
        found = _MARKER.match(text)
        if not found and len(text) <= 40 and stack and re.fullmatch(r"[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ]+[.．]?", stack[-1][1]):
            stack[-1] = (stack[-1][0], f"{stack[-1][1].rstrip('.．')}. {text}")     # 'Ⅱ' 다음 줄 '자연재난'
            unit.headings = [title for _, title in stack[:-1]]
            continue
        kind = _MARKERS[int(found.lastgroup[1:])][0] if found else ""
        if _ATTACHED.match(text) and len(text) <= 60:
            kind = "붙임"
        elif unit.kind == "table":          # 제목을 넣은 한 줄짜리 표
            kind = "box"
        if kind == "▣" and "▣" not in [k for k, _ in stack]:      # 로마 숫자 제목이 있으면 그 아래, 없으면 최상위
            stack = [s for s in stack if s[0] in ("붙임", "장", "Ⅰ")]
        elif kind == "붙임" or kind in _TOP:
            keep = 1 if kind != "붙임" and stack and stack[0][0] == "붙임" else 0
            stack = stack[:keep]
        elif kind in [k for k, _ in stack]:
            stack = stack[:[k for k, _ in stack].index(kind)]
        unit.headings = [title for _, title in stack]
        if kind:
            stack.append((kind, text[:60]))
    return units


class _Collector:
    """문단을 읽는 순서대로 모은다. 표 안의 문단은 표 하나로 합친다."""

    def __init__(self, section: int):
        self.section, self.body, self.tail = section, [], []

    def add(self, kind: str, found: list[tuple[int, str]]):
        """found: (원본 문단 번호, 글자) 목록"""
        found = [(n, t) for n, t in found if t.strip()]
        if found:
            numbers, parts = map(list, zip(*found))
            # 각주와 머리말은 본문 문단 사이를 끊지 않도록 구역 끝에 둔다
            target = self.tail if kind in ("note", "header") else self.body
            target.append(Unit(self.section, kind, "\n".join(parts).replace(AUTO, ""), parts, numbers))

    @property
    def units(self) -> list[Unit]:
        return self.body + self.tail


def _local(node) -> str:
    return node.tag.rsplit("}", 1)[-1]


_SPACES = {"lineBreak": "\n", "tab": "\t", "nbSpace": " ", "fwSpace": " ", "hyphen": "-"}
_CONTAINERS = {"tbl": "table", "footNote": "note", "endNote": "note", "header": "header", "footer": "header"}


def _native_units(found) -> list[Unit]:
    return [Unit(section, kind, "\n".join(parts).replace(AUTO, ""), parts, numbers)
            for section, kind, numbers, parts in found]


def _hwpx_units(path) -> list[Unit]:
    if _native:
        return _native_units(_native.hwpx_units(str(path)))
    units = []
    with zipfile.ZipFile(path) as archive:
        names = [n for n in archive.namelist() if re.fullmatch(r"Contents/section\d+\.xml", n)]
        for name in sorted(names, key=lambda n: int(re.search(r"\d+", n)[0])):
            out = _Collector(int(re.search(r"\d+", name)[0]))
            root = ET.fromstring(archive.read(name))
            numbers = {p: i for i, p in enumerate((n for n in root.iter() if _local(n) == "p"), 1)}
            for node in root:
                if _local(node) == "p":
                    _hwpx_paragraph(node, numbers, out, None)
            units += out.units
    return units


def _hwpx_paragraph(p, numbers: dict, out: _Collector, parts: list | None):
    """parts가 주어지면(표, 각주 안) 거기에 모으고, 아니면 단위로 추가한다."""
    text, nested = [], []

    def walk(node):
        for child in node:
            name = _local(child)
            if name == "t":
                text.append(child.text or "")
                for mark in child:
                    text.append(_SPACES.get(_local(mark), mark.text or "") + (mark.tail or ""))
            elif name == "autoNum":
                if child.get("numType") != "PAGE":      # '그림 1', '표 2'의 번호
                    style = next((n for n in child if _local(n) == "autoNumFormat"), None)
                    get = style.get if style is not None else lambda *_: ""
                    text.append(f"{AUTO}{get('prefixChar') or ''}{child.get('num', '')}{get('suffixChar') or ''}{AUTO}")
            elif name == "mainText":
                text.append(child.text or "")
            elif name in _CONTAINERS or name in ("drawText", "caption"):
                nested.append((name, child))
            elif name not in ("hiddenComment", "fieldBegin", "subText"):    # 숨은 설명, 메모, 누름틀 안내문
                walk(child)

    def paragraphs(node):
        """바로 아래 문단들. 문단 안의 표나 글상자는 그 문단이 처리한다."""
        for child in node:
            if _local(child) == "p":
                yield child
            else:
                yield from paragraphs(child)

    walk(p)
    if parts is not None:
        parts.append((numbers[p], "".join(text)))
    else:
        out.add("text", [(numbers[p], "".join(text))])
    for name, node in nested:
        kind = _CONTAINERS.get(name)
        inner = parts if parts is not None else ([] if kind else None)
        for child in paragraphs(node):
            _hwpx_paragraph(child, numbers, out, inner)
        if parts is None and kind:
            out.add(kind, inner)


_HWP_KINDS = {b"tbl ": "table", b"fn  ": "note", b"en  ": "note", b"head": "header", b"foot": "header"}


def _hwp_units(path) -> list[Unit]:
    units = []
    with olefile.OleFileIO(str(path)) as ole:
        flags = ole.openstream("FileHeader").read()[36]
        if flags & 0b110:       # 암호 또는 배포용: 본문이 암호화되어 있음
            return []
        names = [e for e in ole.listdir() if e[0] == "BodyText"]
        for entry in sorted(names, key=lambda e: int(re.search(r"\d+", e[1])[0])):
            data, section = ole.openstream(entry).read(), int(re.search(r"\d+", entry[1])[0])
            if _native:
                units += _native_units(_native.hwp_section(section, data, bool(flags & 1)))
                continue
            out = _Collector(section)
            for record in _hwp_tree(zlib.decompress(data, -15) if flags & 1 else data):
                if record[0] == 66:
                    _hwp_paragraph(record, out, None)
            units += out.units
    return units


def _hwp_tree(data: bytes) -> list[tuple]:
    """HWP 5.0 레코드를 단계(level)에 따라 (태그, 내용, 하위 레코드, 문단 번호) 트리로 만든다."""
    root: list[tuple] = []
    stack = [(-1, root)]
    pos = number = 0
    while pos + 4 <= len(data):
        head = int.from_bytes(data[pos:pos + 4], "little")
        tag, level, size = head & 0x3FF, head >> 10 & 0x3FF, head >> 20
        pos += 4
        if size == 0xFFF:       # 긴 레코드는 길이를 다음 4바이트에 따로 적는다
            size = int.from_bytes(data[pos:pos + 4], "little")
            pos += 4
        number += tag == 66
        record = (tag, data[pos:pos + size], [], number)
        pos += size
        while stack[-1][0] >= level:
            stack.pop()
        stack[-1][1].append(record)
        stack.append((level, record[2]))
    return root


def _hwp_paragraph(record: tuple, out: _Collector, parts: list | None):
    controls = [r for r in record[2] if r[0] == 71]
    body = next((r[1] for r in record[2] if r[0] == 67), b"")
    text, run, i, order = [], bytearray(), 0, 0
    while i + 1 < len(body):
        code = body[i] | body[i + 1] << 8
        if code >= 32:
            run += body[i:i + 2]
            i += 2
            continue
        text.append(run.decode("utf-16-le", "ignore"))
        run.clear()
        if code in (0, 10, 13) or code >= 24:
            text.append({10: "\n", 24: "-", 30: " ", 31: " "}.get(code, ""))
            i += 2
            continue
        i += 16                 # 표, 그림, 번호 등의 위치 표시
        if code == 9:
            text.append("\t")
        elif code in (1, 2, 3, 11, 12, *range(14, 19), 21, 22, 23):     # 컨트롤 레코드와 순서가 같음
            if order < len(controls):
                text.append(_hwp_inline(controls[order][1]))
            order += 1
    text.append(run.decode("utf-16-le", "ignore"))

    if parts is not None:
        parts.append((record[3], "".join(text)))
    else:
        out.add("text", [(record[3], "".join(text))])

    def paragraphs(node):
        for child in node[2]:
            if child[0] == 66:
                yield child
            else:
                yield from paragraphs(child)

    for control in controls:
        name = control[1][:4][::-1]
        if name == b"tcmt":     # 숨은 설명
            continue
        kind = _HWP_KINDS.get(name)
        inner = parts if parts is not None else ([] if kind else None)
        for child in paragraphs(control):
            _hwp_paragraph(child, out, inner)
        if parts is None and kind:
            out.add(kind, inner)


def _hwp_inline(body: bytes) -> str:
    """문장 안에 글자로 보이는 컨트롤: 자동 번호, 덧말"""
    name = body[:4][::-1]
    if name == b"atno" and len(body) >= 16 and body[4] & 0xF:       # 종류 0은 쪽 번호
        mark = body[12:14].decode("utf-16-le", "ignore"), body[14:16].decode("utf-16-le", "ignore")
        return f"{AUTO}{mark[0]}{int.from_bytes(body[8:10], 'little')}{mark[1]}{AUTO}".replace("\0", "")
    if name == b"tdut" and len(body) >= 6:
        return body[6:6 + 2 * int.from_bytes(body[4:6], "little")].decode("utf-16-le", "ignore")
    return ""


def preview_pieces(path: Path) -> list[str]:
    """배포용 hwp는 본문이 암호화되어 있으므로 한글이 넣어 둔 미리보기(앞부분)로 비교한다."""
    try:
        with olefile.OleFileIO(str(path)) as ole:
            text = ole.openstream("PrvText").read().decode("utf-16-le", "ignore")
    except Exception:
        return []
    return [p for p in map(_norm, re.split(r"[\r\n<>\0]+", text)[:-1]) if len(p) >= 2]


def markdown_units(marked: str) -> list[Unit]:
    """원본을 직접 읽을 수 없는 문서(배포용)는 파서 결과에서 단위를 만든다."""
    out = _Collector(0)
    for block in re.split(r"\n\s*\n", _IMAGE.sub("", marked).replace("**", "")):
        lines = block.strip().splitlines()
        if len(lines) > 1 and lines[0].startswith("|") and is_separator(lines[1]):
            cells = [c for line in lines if not is_separator(line) for c in split_row(line)]
            out.add("table", [(0, c.replace("<br>", "\n").replace("\\|", "|"))
                              for c in cells if not c.startswith(MERGED)])
        else:
            out.add("text", [(0, re.sub(r"^(#+|>)\s+", "", block.strip(), flags=re.M))])
    units = out.units
    for i, unit in enumerate(units):
        unit.index = i
    return add_headings(units)


_NUMBER = re.compile(r"^((?:\d+\.)+|\(?\d+\)|\(?[가-힣][.)]|[①-⑳]|제\d+[편장절조항])\s*")


def _plain_lines(marked: str) -> list[str]:
    lines = (re.sub(r"^[#>\s]+", "", x).replace("**", "").strip()
             for x in marked.splitlines() if not x.startswith("|"))
    return [x for x in lines if x]


def add_numbers(units: list[Unit], marked: str) -> list[Unit]:
    """'1.', '가.'처럼 한글이 자동으로 매긴 번호는 원문 글자에 없으므로 파서 결과에서 가져온다."""
    lines, pos = _plain_lines(marked), 0
    keys = [_norm(x) for x in lines]
    for unit in units:
        key = _norm(unit.text)
        if unit.kind != "text" or not key:
            continue
        for i in range(pos, min(pos + 200, len(lines))):
            if keys[i].endswith(key):
                found = _NUMBER.match(lines[i])
                if found and _norm(found[1]) + key == keys[i]:
                    unit.text = f"{found[1]} {unit.text}"
                pos = i + 1
                break
    return units


_BULLETS = "□■○●◦•∙·▪▫◇◆◈❍▶▷▸►☞✓✔★☆" + "".join(map(chr, SYMBOLS))


def restore_symbols(marked: str, units: list[Unit]) -> str:
    """파서가 '-'로 바꾸거나 지운 줄머리 기호(□ ■ ○ • 등)를 원문대로 되돌린다."""
    if _native:
        return _native.restore_symbols(marked, [p for u in units for p in u.parts], _BULLETS)
    symbols: dict[str, str] = {}
    for part in (line for u in units for p in u.parts for line in p.replace(AUTO, "").splitlines()):
        key = _norm(part)
        if len(re.findall(r"[^\W\d_]", key)) < 2:       # '△5.6', '-3' 같은 수치는 건드리지 않음
            continue
        found = re.match(rf"\s*([{_BULLETS}]+)\s*(?=\S)", part)
        symbol = found[1] if found else ""
        if symbols.setdefault(key, symbol) != symbol:   # 기호가 있는 것과 없는 것이 섞이면 그대로 둔다
            symbols[key] = ""

    def fix(text: str) -> str:
        symbol = symbols.get(_norm(text))
        if not symbol:
            return text
        head = re.match(r"(\s*(?:#+\s+|>\s+)?(?:\*\*)?)(?:[-•]\s+)?", text)
        rest = text[head.end():]
        return head[1] + (rest if rest.lstrip(" *").startswith(symbol) else f"{symbol} {rest}")

    out = []
    for line in marked.splitlines():
        if line.startswith("|") and not is_separator(line):
            line = markdown_row([
                (MERGED if c.startswith(MERGED) else "")
                + "<br>".join(fix(x) for x in c.lstrip(MERGED).split("<br>")) for c in split_row(line)])
        elif not line.startswith("|"):
            line = fix(line)
        out.append(line)
    return "\n".join(out) + "\n"


@dataclass
class Match:
    """인용문을 원문에서 찾은 결과"""
    how: str                    # exact: 연속해서 일치 / lines: 줄마다 순서대로 있으나 사이에 다른 글자가 있음
    section: int
    start: int                  # 원본 문단 번호
    end: int
    text: str                   # 그 범위의 원문 (사이에 낀 글자 포함)
    others: list[tuple[int, int, int]] = field(default_factory=list)    # 같은 문장이 나오는 다른 위치


def _squeeze(text: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text.replace(AUTO, "")))


def find_quote(units: list[Unit], quote: str, gap: int = 20) -> Match | None:
    """인용문의 원문 위치를 찾는다. 숫자나 글자가 하나라도 다르면 찾지 못한 것으로 본다.

    여러 줄 인용은 줄 사이에 표 머리글, 번호, 기호가 끼어 있을 수 있어 줄 단위로도 찾는다.
    줄과 줄 사이는 최대 gap개 문단까지만 허용한다.
    """
    lines = [x for x in map(_squeeze, quote.splitlines()) if x]
    if not lines:
        return None
    best, exact = None, []
    for section in sorted({u.section for u in units}):
        parts = sorted(((n, i, p) for u in units if u.section == section
                        for i, (n, p) in enumerate(zip(u.numbers, u.parts))), key=lambda x: x[0])
        text, owner = "", []    # owner[k]: k번째 글자가 속한 parts의 순번
        for k, (_, _, part) in enumerate(parts):
            piece = _squeeze(part)
            text += piece
            owner += [k] * len(piece)

        def match(how: str, a: int, b: int) -> Match:
            return Match(how, section, parts[a][0], parts[b][0],
                         "\n".join(p.replace(AUTO, "") for _, _, p in parts[a:b + 1]))

        whole = "".join(lines)
        at = text.find(whole)
        while at >= 0:
            exact.append(match("exact", owner[at], owner[at + len(whole) - 1]))
            at = text.find(whole, at + 1)
        at = text.find(lines[0]) if len(lines) > 1 else -1
        while at >= 0:
            pos, first = at + len(lines[0]), owner[at]
            for line in lines[1:]:
                nxt = text.find(line, pos)
                if nxt < 0 or owner[nxt] - owner[pos - 1] > gap:
                    break
                pos = nxt + len(line)
            else:
                found = match("lines", first, owner[pos - 1])
                if best is None or found.end - found.start < best.end - best.start:
                    best = found
            at = text.find(lines[0], at + 1)
    if exact:
        best = exact[0]
        best.others = [(m.section, m.start, m.end) for m in exact[1:]]
    return best


# ---------------------------------------------------------------- 4. 표

def markdown_row(cells: list[str]) -> str:
    return "| " + " | ".join(c.replace("\n", "<br>") for c in cells) + " |"


def split_row(line: str) -> list[str]:
    line = re.sub(r"^\||(?<!\\)\|$", "", line.strip())
    return [c.strip() for c in re.split(r"(?<!\\)\|", line)]


def is_separator(line: str) -> bool:
    return bool(re.fullmatch(r"\|(\s*:?-+:?\s*\|)+", line.strip()))


def mark_merged(plain: str, repeated: str) -> str:
    """plain에서는 비어 있고 repeated에서는 채워진 칸 = 병합으로 채워진 칸"""
    before, after = plain.splitlines(), repeated.splitlines()
    if len(before) != len(after):
        return repeated
    for i, (a, b) in enumerate(zip(before, after)):
        if a != b and b.startswith("|"):
            x, y = split_row(a), split_row(b)
            if len(x) == len(y):
                after[i] = markdown_row([MERGED + q if q and not p else q for p, q in zip(x, y)])
    return "\n".join(after)


class _TableHTML(HTMLParser):
    """HTML 표를 읽어 병합 셀을 모든 칸에 채운 격자로 바꾼다. 표 안의 표는 따로 뺀다."""

    def __init__(self):
        super().__init__()
        self.stack: list[dict] = []
        self.tables: list[list[list[str]]] = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "table":
            self.stack.append({"grid": {}, "row": -1, "cell": None, "order": len(self.tables)})
            self.tables.append([])
        elif not self.stack:
            return
        elif tag == "tr":
            self.stack[-1]["row"] += 1
        elif tag in ("td", "th"):
            table, col = self.stack[-1], 0
            while (table["row"], col) in table["grid"]:
                col += 1
            cell = {"text": "", "at": (table["row"], col)}
            for r in range(int(attrs.get("rowspan") or 1)):
                for c in range(int(attrs.get("colspan") or 1)):
                    table["grid"][table["row"] + r, col + c] = cell
            table["cell"] = cell
        elif tag == "br" and self.stack[-1]["cell"]:
            self.stack[-1]["cell"]["text"] += "\n"

    def handle_endtag(self, tag):
        if not self.stack:
            return
        if tag in ("td", "th"):
            self.stack[-1]["cell"] = None
        elif tag == "table":
            table = self.stack.pop()
            grid = table["grid"]
            if grid:
                rows = max(r for r, _ in grid) + 1
                cols = max(c for _, c in grid) + 1
                self.tables[table["order"]] = [
                    [self._cell(grid.get((r, c)), (r, c)) for c in range(cols)] for r in range(rows)]

    @staticmethod
    def _cell(cell, at) -> str:
        text = cell["text"].strip().replace("|", "\\|") if cell else ""
        return MERGED + text if text and cell["at"] != at else text

    def handle_data(self, data):
        if self.stack and self.stack[-1]["cell"]:
            self.stack[-1]["cell"]["text"] += data


def html_tables_to_markdown(text: str) -> str:
    out, pos, depth, start = [], 0, 0, 0
    for tag in re.finditer(r"<(/?)table\b[^>]*>", text):
        if not tag[1]:
            if depth == 0:
                start = tag.start()
            depth += 1
        elif depth:
            depth -= 1
            if depth == 0:
                reader = _TableHTML()
                reader.feed(text[start:tag.end()])
                out.append(text[pos:start])
                for grid in filter(None, reader.tables):
                    lines = [markdown_row(row) for row in grid]
                    lines.insert(1, "|" + " --- |" * len(grid[0]))
                    out.append("\n\n" + "\n".join(lines) + "\n\n")
                pos = tag.end()
    out.append(text[pos:])
    return "".join(out)


_NO_NAME = re.compile(r"[\W_]*(?:구\s*분|항\s*목|분\s*류)?[\W_]*")      # 뜻이 없는 행 머리글


def merged_left(row: list[str]) -> list[bool]:
    """각 칸이 왼쪽 칸과 가로로 병합된 칸인지"""
    plain = [c.lstrip(MERGED) for c in row]
    return [i > 0 and c.startswith(MERGED) and plain[i] == plain[i - 1] for i, c in enumerate(row)]


def header_rows(rows: list[list[str]]) -> int:
    """머리글이 몇 줄인지. '구분|2025|2025' 아래 '구분|상반기|하반기'면 2줄."""
    count = 1
    while (count < min(3, len(rows) - 1) and rows[count][0].startswith(MERGED)
           and any(merged_left(rows[count - 1]))):
        count += 1
    return count


def is_form(rows: list[list[str]]) -> bool:
    """신청서 같은 서식인지. 본문 칸이 가로로 많이 병합되어 있으면 열 제목이 의미가 없다."""
    flags = [f for row in rows[1:] for f in merged_left(row)]
    return bool(flags) and sum(flags) / len(flags) >= 0.3


def is_full_width(row: list[str]) -> bool:
    return len(row) > 1 and bool(row[0]) and all(merged_left(row)[1:])


# ---------------------------------------------------------------- 5. 청크

def split_long(text: str, limit: int) -> list[str]:
    """긴 글을 문장 끝에서 나눈다. 문장이 한도보다 길면 글자 수로 자른다."""
    parts, now = [], ""
    for sentence in re.split(r"(?<=[.!?。])\s+|\n", text):
        while len(sentence) > limit:
            if now:
                parts.append(now)
                now = ""
            parts.append(sentence[:limit])
            sentence = sentence[limit:]
        if now and len(now) + len(sentence) + 1 > limit:
            parts.append(now)
            now = ""
        now = f"{now} {sentence}".strip()
    return parts + [now] if now else parts


@dataclass
class Number:
    """표의 숫자 하나와 그 맥락"""
    source: str
    section: str                # 상위 제목
    table: str                  # 표 제목
    row: str                    # 행 이름
    column: str                 # 열 이름 (머리글이 여러 줄이면 '2025년 > 상반기')
    raw: str                    # 원문 표기 그대로
    value: float | int | None   # 계산에 쓰는 값. 뜻이 하나로 정해지지 않으면 None
    unit: str
    table_index: int            # 문서에서 몇 번째 표인지 (0부터)
    r: int
    c: int


_NUM = re.compile(r"([△▲+\-−–]?)\s*(\d{1,3}(?:,\d{3})+|0|[1-9]\d*)(\.\d+)?\s*"
                  r"(%p?|℃|°C|[㎡㎥㎞㎝㎜㎏]|[가-힣]{1,4}|[A-Za-z]{1,4})?")
_UNIT = re.compile(r"단\s*위\s*[:：]?\s*([^)）\]】,]{1,20})")
_UNIT_WORD = r"(?:[천백만억조]\s*)*(?:원|명|개|건|회|대|척|년|월|일|시간|점|%|℃|㎡|㎥|톤|kg|km|cm|mm|m)|[천백만]*[만억조]"
_COLUMN_UNIT = re.compile(rf"[(（]\s*({_UNIT_WORD})\s*[)）]|(?:^|> )({_UNIT_WORD})$")
_CODE = re.compile(r"코드|번호|연번|순번|분류|전화|우편|(?i:^no\.?$)")      # 계산할 수 없는 숫자
_INLINE_TAG = re.compile(r"</?(?:sup|sub|u|b|i|em|strong)>")


def parse_number(text: str) -> tuple[float | int | None, str] | None:
    """'1,234', '12.5%', '△5.6' -> (값, 단위). 숫자 칸이 아니면 None.

    929(70), 3~5, 전화번호처럼 숫자 하나로 정할 수 없는 것은 숫자 칸으로 보지 않는다.
    △는 음수로 읽는다. ▲는 증가와 감소 양쪽으로 쓰이므로 값을 비운다.
    """
    found = _NUM.fullmatch(text.replace(MERGED, "").strip())
    if not found:
        return None
    sign, whole, fraction, unit = found.groups()
    if sign == "▲":
        return None, unit or ""
    value = float(whole.replace(",", "") + fraction) if fraction else int(whole.replace(",", ""))
    return (-value if sign and sign != "+" else value), unit or ""


def is_number(text: str) -> bool:
    return parse_number(text) is not None


@dataclass
class _Grid:
    """머리글과 행 이름을 구분해 놓은 표"""
    titles: list[str]
    rows: list[list[str]]       # 병합 표시(MERGED)가 남아 있는 칸
    head: int                   # 머리글 줄 수
    label: int                  # 행 이름 칸 수
    form: bool
    numeric: bool               # 숫자 표인지
    top: int                    # 제목으로 떼어 낸 맨 윗줄 수

    def column(self, c: int) -> str:
        names = [_cell_text(row[c]) for row in self.rows[:self.head]]
        return " > ".join(n for i, n in enumerate(names) if n and n not in names[:i])

    def name(self, row: list[str]) -> str:
        names = [_cell_text(x) for x in row[:self.label]]
        return " > ".join(n for i, n in enumerate(names) if n and n not in names[:i])


def _cell_text(cell: str) -> str:
    return " ".join(_INLINE_TAG.sub("", cell).replace(MERGED, "").replace("<br>", " ").replace("\\|", "|").split())


def read_grid(lines: list[str], before: list[str]) -> _Grid:
    """before: 표 바로 앞 문단들. 표 제목이나 단위일 가능성이 높다."""
    rows = [split_row(line) for line in lines if not is_separator(line)]
    titles = [p for p in before[-2:] if len(p) <= 80]
    if len(titles) == 2 and "단위" not in titles[1]:
        titles = titles[1:]
    top = 0
    while len(rows) > 1 and is_full_width(rows[0]):     # 표 맨 위에 병합된 제목 줄
        titles.append(_cell_text(rows.pop(0)[0]))
        top += 1
    form = is_form(rows)
    head = 0 if form else header_rows(rows)
    body, label, numeric = rows[head:], 0, False
    if body and not form and len(rows[0]) > 1:
        def share(c):
            cells = [x for x in (_cell_text(row[c]) for row in body) if x and x != "-"]
            return sum(map(is_number, cells)) / len(cells) if cells else 0
        shares = [share(c) for c in range(len(rows[0]))]
        # 왼쪽부터 숫자가 아닌 칸을 행 이름으로 본다. 첫 칸은 연도처럼 숫자여도 행 이름이다.
        label = next((c for c in range(1, len(shares)) if shares[c] >= 0.5), 0)
        # 머리글이 숫자뿐이면(머리글 없는 표) 이름을 붙일 수 없으므로 제외
        named = sum(not is_number(_cell_text(x)) for x in rows[0]) if head else 0
        numeric = label > 0 and named > 0 and sum(x >= 0.5 for x in shares[1:]) / (len(shares) - 1) >= 0.3
    return _Grid(titles, rows, head, label or 1, form, numeric, top)


def _blocks(doc: ParsedDoc):
    """마크다운을 (상위 제목 목록, 본문 | None, 표 | None)로 나눈다."""
    blocks, units = [], []
    for block in re.split(r"\n\s*\n", _INLINE_TAG.sub("", _IMAGE.sub("", doc.marked)).replace("**", "")):
        block = _ITALIC.sub(r"\1", block).strip()
        if not _norm(block) and not re.search(r"[①-⑳]", block):
            continue
        lines = block.splitlines()
        table = len(lines) > 1 and lines[0].startswith("|") and is_separator(lines[1])
        if table:
            cells = [_cell_text(c) for x in lines if not is_separator(x) for c in split_row(x)
                     if not c.startswith(MERGED)]
            cells = [c for c in cells if c]
            units.append(Unit(0, "table", " ".join(cells), cells))
        else:
            block = re.sub(r"^(#+|>)\s+", "", block, flags=re.M).strip()
            units.append(Unit(0, "text", block, [block]))
        blocks.append((lines, table))
    before: list[str] = []
    for (lines, table), unit in zip(blocks, add_headings(units)):
        path = [_standard(h) for h in unit.headings]
        if table:
            grid = read_grid([_standard(x) for x in lines], before)
            before = []
            yield path, None, grid
        else:
            text = _standard(unit.text)
            before.append(" ".join(text.split()))
            yield path, text, None


def numbers(doc: ParsedDoc) -> list[Number]:
    """숫자 표의 모든 숫자에 표 제목, 행 이름, 열 이름, 단위를 붙인다."""
    found, index = [], -1
    for path, _, grid in _blocks(doc):
        if grid is None:
            continue
        index += 1
        if not grid.numeric:
            continue
        title = " ".join(grid.titles)
        common = _UNIT.search(title)
        for r, row in enumerate(grid.rows[grid.head:], grid.head):
            for c in range(grid.label, len(row)):
                if row[c].startswith(MERGED):
                    continue
                raw = _cell_text(row[c])
                parsed = parse_number(raw)
                if parsed is None:
                    continue
                column = grid.column(c)
                if _CODE.search(column):
                    continue
                named = _COLUMN_UNIT.search(column) or _COLUMN_UNIT.search(grid.name(row))
                unit = parsed[1] or ((named[1] or named[2]) if named else common[1].strip() if common else "")
                found.append(Number(doc.source, " > ".join(path), title, grid.name(row), column,
                                    raw, parsed[0], unit, index, r + grid.top, c))
    return found


def _named_row(grid: _Grid, row: list[str], names: list[str]) -> str:
    """칸마다 열 이름을 붙인 한 줄: '서울 | 2023년 [전입: 1,200 | 전출: 1,300] | 순이동: -100'

    같은 말이 되풀이되면 검색이 흐려지므로, 여러 칸에 걸친 열 이름은 한 번만 쓰고 '구분'은 뺀다.
    """
    texts = map(_cell_text, row)
    cells = [(name, text, c) for c, (name, text, merged) in enumerate(zip(names, texts, merged_left(row)))
             if text and not merged]
    parts = []
    for name, group in groupby((x for x in cells if x[2] < grid.label), key=lambda x: x[0]):
        text = " > ".join(dict.fromkeys(x[1] for x in group))
        parts.append(text if _NO_NAME.fullmatch(name) else f"{name}: {text}")
    for upper, group in groupby((x for x in cells if x[2] >= grid.label), key=lambda x: x[0].rpartition(" > ")[0]):
        group = list(group)
        if upper and len(group) > 1:
            inner = " | ".join(f"{name.rpartition(' > ')[2]}: {text}" for name, text, _ in group)
            parts.append(f"{upper} [{inner}]")
        else:
            parts += [f"{name}: {text}" if name else text for name, text, _ in group]
    return " | ".join(parts)


def _table_lines(grid: _Grid) -> tuple[list[str], list[str]]:
    """(청크마다 반복할 머리말, 행마다 한 줄)"""
    if grid.numeric:
        names = [grid.column(c) for c in range(len(grid.rows[0]))]
        return grid.titles, [_named_row(grid, row, names) for row in grid.rows[grid.head:]]
    body = [["" if m else _cell_text(c) for c, m in zip(row, merged_left(row))] for row in grid.rows]
    if grid.form:
        return grid.titles, [" | ".join(filter(None, row)) for row in body]
    head = [markdown_row([_cell_text(c) for c in row]) for row in grid.rows[:grid.head]]
    head.insert(1, "|" + " --- |" * len(grid.rows[0]))
    return grid.titles + head, [markdown_row(row) for row in body[grid.head:]]


def short_name(source: str) -> str:
    """파일 이름에서 날짜, 번호, 괄호를 뺀 짧은 문서 이름: '1214(15조간) 2026년 11월 수출입 동향' -> '수출입 동향'

    모든 청크에 들어가므로 길면 자리를 차지하고, 날짜는 질문 속 날짜와 엉뚱하게 맞는다. 전체 이름은 source에 있다.
    """
    stem = Path(source).stem
    name = re.sub(r"\([^)]*\)|\[[^\]]*\]|['’]?\d[\d.\-~]*\s*(?:년도?|월|일|분기)?|보도\s*자료", " ", stem)
    name = " ".join(re.sub(r"[\W_]+", " ", name).split())
    return (name if len(name) >= 2 else stem)[:NAME_CHARS].strip()


def chunk(doc: ParsedDoc, max_chars: int = MAX_CHARS, min_chars: int = MIN_CHARS,
          table_chars: int = TABLE_CHARS) -> list[Chunk]:
    """본문은 max_chars자까지 모으고, 숫자 표는 table_chars자 안에서 따로 둔다."""
    table_chars = min(table_chars, max_chars)
    name, last = short_name(doc.source), ""
    chunks: list[Chunk] = []
    buffer: list[str] = []
    paths: list[list[str]] = []

    def add(body: str, kind: str, path: list[str], rows: int = 0):
        shown = path
        if kind == "table":
            # 표 청크에는 가장 가까운 제목만 짧게 붙인다. 전체 경로는 section에 있다.
            lines = {_norm(x) for x in body.split("\n")[:3]}
            shown = [h[:TITLE_CHARS] for h in path if _norm(h) not in lines][-1:]
        context = " > ".join([name, *filter(None, shown)])
        chunks.append(Chunk(f"[{context}]\n{body}", doc.source, " > ".join(path), kind, len(chunks), rows))

    def flush():
        if buffer:
            shared = paths[0]
            for path in paths[1:]:      # 합친 조각들의 공통 상위 제목
                shared = [a for a, b in zip(shared, path) if a == b][:len(shared)]
            add("\n".join(buffer), "text", shared)
            buffer.clear()
            paths.clear()

    for path, text, grid in _blocks(doc):
        if grid is None:
            last = " ".join(text.split())
            size = sum(map(len, buffer))
            # 새 제목 아래로 넘어갔고 이미 충분히 길면 끊는다. 짧으면 이어 붙인다.
            if buffer and size >= min_chars and path != paths[-1] and len(path) <= len(paths[-1]):
                flush()
            for part in split_long(text, max_chars) if len(text) > max_chars else [text]:
                if buffer and sum(map(len, buffer)) + len(part) > max_chars:
                    flush()
                buffer.append(part)
                paths.append(path)
            continue
        limit = table_chars if grid.numeric else max_chars
        prefix, lines = _table_lines(grid)
        if not grid.titles and last:        # 표 제목으로 보기에는 긴 앞 문장
            prefix = [last[-TITLE_CHARS:], *prefix]
        last = ""
        if sum(map(len, prefix)) > limit * 0.6:     # 머리글 자체가 긴 표는 본문처럼 나눈다
            prefix, lines = [], prefix + lines
        room = limit - sum(map(len, prefix))
        groups: list[list[str]] = [[]]
        for line in lines:
            for part in split_long(line, room) if len(line) > room else [line]:
                if groups[-1] and sum(map(len, groups[-1])) + len(part) > room:
                    groups.append([])
                if part:
                    groups[-1].append(part)
        groups = [g for g in groups if g] or ([[]] if prefix else [])
        bodies = ["\n".join(prefix + g) for g in groups]
        tail = "\n".join(grid.titles)
        # 작은 서식이나 글 표는 바로 앞 본문과 한 청크로 둔다. 숫자 표는 검색이 흐려지지 않게 따로 둔다.
        together = not grid.numeric and len(bodies) == 1 and sum(map(len, buffer)) + len(bodies[0]) <= max_chars
        if (together or grid.numeric) and buffer and tail and buffer[-1].split() == tail.split():
            buffer.pop()                    # 표 제목이 두 번 나오지 않게
            paths.pop()
        if together:
            buffer.append(bodies[0])
            paths.append(path)
            continue
        flush()
        for body, group in zip(bodies, groups):
            add(body, "table", path, len(group))
    flush()
    # 머리말에만 적힌 문서 이름이나 행사명도 검색되도록 첫 청크에 한 번 넣는다. 쪽 번호 같은 것은 뺀다
    body = _norm(doc.markdown)
    running = dict.fromkeys(" ".join(u.text.split()) for u in doc.units if u.kind == "header")
    running = [t for t in running if len(re.findall(r"[^\W\d_]", t)) >= 4 and _norm(t) not in body]
    if chunks and running:
        first, rest = chunks[0].text.split("\n", 1)
        chunks[0].text = f"{first}\n머리말: {' / '.join(running)}\n{rest}"
    return chunks


def to_langchain(chunks: list[Chunk]):
    from langchain_core.documents import Document
    return [Document(page_content=c.text,
                     metadata={"source": c.source, "section": c.section,
                               "kind": c.kind, "index": c.index}) for c in chunks]


def find_files(inputs: list[str]) -> list[Path]:
    files = []
    for item in map(Path, inputs):
        found = sorted(item.rglob("*")) if item.is_dir() else [item]
        files += [f for f in found if item.is_file() or
                  (f.suffix.lower() in SUFFIXES and not f.name.startswith("~"))]
    return files


if _native:
    _norm, _reference, coverage = _native.norm, _native.reference, _native.coverage
    split_row, _cell_text, mark_merged = _native.split_row, _native.cell_text, _native.mark_merged
    is_number = _native.is_number

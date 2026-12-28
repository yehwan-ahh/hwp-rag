# hwp-rag

HWP·HWPX 문서를 **근거를 추적할 수 있는 RAG 데이터**로 바꾸는 파이썬 라이브러리이자 명령줄 도구입니다.

- **표 숫자에 행·열 이름을 붙입니다.** `구분: 강풍 | 계: 2,811 | 1월: 225`
- **인용문이 원문에 정말 있는지 확인합니다.** 숫자나 글자가 하나라도 다르면 찾지 못한 것으로 봅니다.
- **모든 문단에 원본 문단 번호와 상위 제목이 붙습니다.**
- **빠진 글자를 스스로 검사합니다.** 원본을 따로 읽어 변환 결과와 비교하고, 보존율을 파일마다 알려 줍니다.

> **English.** hwp-rag turns Korean HWP/HWPX documents into RAG chunks you can trace back to the source: every table
> number keeps its row and column names, every paragraph keeps its original number, and `find_quote` checks whether a
> quoted sentence really appears in the document. Conversion is built on [unhwp](https://github.com/iyulab/unhwp).

## 설치

Python 3.10 이상이 필요합니다.

```bash
pip install git+https://github.com/yehwan-ahh/hwp-rag
```

## 사용법

```bash
hwp-rag 공고.hwp 문서폴더 -o output
hwp-rag 공고.hwp --candidates      # 지원 공고문의 대상, 예외, 기간 후보도 찾기
```

| 결과 파일 | 내용 |
|---|---|
| `chunks.jsonl` | 제목 경로가 붙은 청크 (기본 최대 800자) |
| `units.jsonl` | 원문 문단과 표. 문단 번호와 상위 제목 포함 |
| `numbers.csv` | 표의 숫자마다 표 제목, 행, 열, 값, 단위 |
| `candidates.csv` | `--candidates`를 썼을 때 조건 후보 |
| `문서이름.md` | 마크다운 |
| `report.csv` | 파일별 상태와 보존율 (`ok`가 아닌 파일만 확인) |

```python
from hwp_rag import parse, chunk, numbers, find_quote

doc = parse("공고.hwp")
print(doc.status, doc.coverage)             # ok 1.0

for c in chunk(doc, max_chars=800):
    print(c.section, c.text)

for n in numbers(doc):
    print(n.row, n.column, n.raw, n.value, n.unit)

# LLM이 답한 인용문이 원문에 있는지 확인
found = find_quote(doc.units, "국세나 지방세를 체납 중인 소상공인")
print(found and (found.section, found.start, found.end))   # 구역과 원본 문단 번호, 없으면 None
```

LangChain을 쓴다면 `to_langchain(chunk(doc))`로 `Document` 목록을 얻을 수 있습니다.

## 다른 파서와 비교

표를 청크로 나눈 뒤에도 숫자가 행 이름, 열 이름과 함께 남는지 비교했습니다. 정답은 어떤 파서도 거치지 않고 HWPX 원본 XML에서 직접 만들었습니다.

![표 숫자의 맥락 보존 비교](docs/number_context.png)

| 방법 | 같은 청크 | 같은 줄 | 검색 성공 | 검색 속도 | 변환 속도 | 가장 긴 청크 |
|---|---:|---:|---:|---:|---:|---:|
| **hwp-rag** | **96.6%** | **95.6%** | 74.5% | 0.062ms | 73ms | 924자 |
| kordoc 자체 청크 | **96.6%** | 2.5% | **81.6%** | 0.067ms | 101ms | 3,934자 |
| syhwp + 일반 분할 | 82.6% | 2.4% | 73.2% | **0.038ms** | 27ms | 798자 |
| kordoc + 일반 분할 | 81.4% | 2.5% | 71.6% | **0.038ms** | 93ms | 798자 |
| unhwp + 일반 분할 | 78.8% | 2.4% | 70.1% | 0.041ms | **9ms** | 798자 |
| hwpdown + 일반 분할 | 67.9% | 2.4% | 61.8% | 0.042ms | 36ms | 798자 |
| rhwp-python + 일반 분할 | 61.3% | 2.4% | 54.7% | 0.041ms | 32ms | 799자 |

"일반 분할"은 LangChain `RecursiveCharacterTextSplitter`(800자, 겹침 없음)입니다. 검색 속도는 질문 하나, 변환 속도는 문서 하나에 걸린 평균 시간이고 낮을수록 빠릅니다.

**앞서는 점**

- 숫자가 있는 줄만 읽어도 어느 행, 어느 열의 값인지 알 수 있습니다. 다른 방법은 표의 첫 줄까지 거슬러 올라가야 합니다.
- 행·열 이름을 지키면서도 청크 길이가 일정합니다. kordoc은 표를 자르지 않아 큰 표는 청크 하나가 3,934자까지 커집니다.

**뒤지는 점**

- 검색 성공률은 kordoc 자체 청크가 더 높습니다. 표마다 비율을 내어 평균하면 차이가 더 벌어집니다(82.7% 대 90.2%).
- 변환이 unhwp보다 약 8배 오래 걸립니다. unhwp로 변환한 뒤 원본을 따로 읽어 글자를 대조하고 표에 이름을 붙이기 때문입니다.
- 줄마다 열 이름을 반복하므로 전체 글자 수가 unhwp + 일반 분할보다 약 20% 많습니다.

**읽을 때 주의할 점**

- 문서는 9개이고, 숫자 1,515개 중 1,253개가 재난 통계 보고서 하나에서 나왔습니다. 큰 표가 많은 문서에 치우친 결과입니다.
- 검색 속도는 모두 0.1ms 아래라 실제 사용에서 느껴질 차이는 아닙니다. 파서의 성능보다는 청크 수와 글자 수에 따라 달라집니다.
- 검색은 글자 단위 BM25로만 시험했습니다. 임베딩 검색과 LLM 답변의 정확도는 재지 않았습니다.
- 본문 변환 자체는 unhwp가 합니다. 공개 벤치마크 [hwp-parser-bench](https://github.com/RionHwang0/hwp-parser-bench)의 합성 문서 26개에서 hwp-rag, unhwp, kordoc은 글자와 칸 위치가 모두 100%로 같았습니다. 이 부분은 hwp-rag의 장점이 아닙니다.

재현 방법과 전체 수치는 [benchmarks](benchmarks/README.md)에 있습니다.

## 어떤 도구를 쓰면 좋을까요

| 하려는 일 | 추천 |
|---|---|
| 답변의 숫자와 인용을 원문과 대조해야 하는 RAG | hwp-rag |
| 큰 표를 통째로 검색, PDF·DOCX·스캔 문서까지 처리 | [kordoc](https://github.com/chrisryugj/kordoc) |
| 빠른 마크다운 변환만 필요 | [unhwp](https://github.com/iyulab/unhwp) |
| 화면 표시나 편집 | [rhwp](https://github.com/edwardkim/rhwp) |

## 지원 공고문의 조건 후보

`--candidates`는 지원 대상, 예외 조건, 신청기간이 적힌 문단을 규칙으로 찾습니다. 빠뜨리지 않는 쪽에 맞춘 **1차 목록**이라 사람이나 LLM의 확인이 필요합니다.

공고문 11개에서 사람이 확정한 근거 173개로 재면 83.8%가 후보에 들었고, 후보 중 확정 근거와 겹친 비율은 30%였습니다. 이 정답 자료는 공개하지 않으므로 재현할 수 없는 참고 수치입니다.

## 한계

- 이미지 안의 글자, 암호가 걸린 문서, PDF는 읽지 못합니다.
- 배포용 문서는 Node.js와 `npm install -g kordoc`이 있어야 읽습니다.
- 제목 단계는 줄머리 기호(Ⅰ, 1., 가., □, ○ 등)로 추정하므로 기호가 없는 문서에서는 비어 있을 수 있습니다.

## 라이선스와 고지

코드는 [MIT 라이선스](LICENSE)입니다. unhwp(MIT)와 olefile(BSD)을 사용합니다. `tests/fixtures`의 문서는 hwp-parser-bench(MIT)에서 가져왔습니다.

본 제품은 한글과컴퓨터의 한글 문서 파일(.hwp) 공개 문서를 참고하여 개발하였습니다. 한글과컴퓨터와는 관계가 없는 독립 프로젝트입니다.

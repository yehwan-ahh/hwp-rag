# hwp-rag

HWP·HWPX 문서를 **근거를 추적할 수 있는 RAG 데이터**로 바꾸는 파이썬 라이브러리이자 명령줄 도구입니다.

- **표 숫자에 행·열 이름을 붙입니다.** `강풍 | 계: 2,811 | 1월: 225`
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

[Rust](https://rustup.rs)가 있으면 설치할 때 빠른 확장을 함께 만듭니다. 없으면 파이썬 코드가 같은 일을 하며, 결과는 같고 느리기만 합니다.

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

청크를 바로 검색할 수도 있습니다. 형태소 분석기나 벡터 DB 없이 쓰는 키워드 검색(BM25)입니다.

```python
from hwp_rag import Index

index = Index(chunk(doc))                       # 여러 문서의 청크를 함께 넣어도 됨
index.search("신청 자격", top=5)                 # 가까운 청크
index.search_rows("시도별 인구이동 서울 전입")     # 표 숫자를 묻는 질문: 표에서 관련된 행만 골라 2,400자 안에
```

`search_rows`는 짧은 표 행을 앞세우므로 본문 내용을 찾을 때는 `search`를 쓰세요.

LangChain을 쓴다면 `to_langchain(chunk(doc))`로 `Document` 목록을 얻을 수 있습니다.

## 다른 파서와 비교

표의 숫자를 검색으로 찾을 수 있는지, 숫자가 행 이름, 열 이름과 함께 남는지 비교했습니다. 정답은 어떤 파서도 거치지 않고 HWPX 원본 XML에서 직접 만들었습니다.

![표 숫자 검색과 변환 속도 비교](docs/number_context.png)

| 방법 | 같은 줄 | 검색: 통계 보도자료 | 검색: 그 밖의 보도자료 | 검색: 공개 저장소 | 변환 | 가장 긴 청크 |
|---|---:|---:|---:|---:|---:|---:|
| **hwp-rag** | **88.3%** | **80.6%** | **75.0%** | **96.4%** | 68ms | 1,013자 |
| kordoc 자체 청크 | 5.7% | 52.7% | 67.6% | 95.6% | 402ms | 5,801자 |
| kordoc + 일반 분할 | 4.7% | 53.2% | 63.8% | 86.0% | 391ms | 799자 |
| unhwp + 일반 분할 | 3.4% | 52.9% | 60.5% | 87.7% | **26ms** | 799자 |
| syhwp + 일반 분할 | 6.3% | 47.2% | 61.4% | 87.5% | 102ms | 800자 |
| hwpdown + 일반 분할 | 3.5% | 42.2% | 57.8% | 82.6% | 131ms | 799자 |
| rhwp-python + 일반 분할 | 3.0% | 34.3% | 47.2% | 77.4% | 143ms | 800자 |

- **검색:** `행 이름 열 이름`으로 찾은 상위 2,400자 안에 숫자, 행 이름, 열 이름이 한 청크로 든 비율입니다. 모든 방법에 같은 검색(BM25)을 썼고, 표마다 비율을 내어 평균했습니다.
- **같은 줄:** 셋이 한 줄에 있는 비율(통계 보도자료). **변환:** 문서 하나를 읽어 청크로 만드는 평균 시간입니다.
- "일반 분할"은 LangChain `RecursiveCharacterTextSplitter`(800자, 겹침 없음)입니다.

질문 방식을 바꿔도 비교했습니다. 앞이 hwp-rag, 뒤가 kordoc 자체 청크입니다.

| 문서 묶음 | 문서 / 표 | 질문에 표 제목 포함 | 모든 문서를 한꺼번에 검색 | `search_rows` 사용 (hwp-rag만) |
|---|---:|---:|---:|---:|
| 통계 보도자료 | 16개 / 328개 | 82.3% / 46.3% | 72.7% / 35.4% | 88.0% |
| 그 밖의 보도자료 | 9개 / 49개 | 91.5% / 72.9% | 87.2% / 67.0% | 78.8% |
| 공개 저장소 문서 | 9개 / 68개 | 96.3% / 56.7% | 98.4% / 54.2% | 97.2% |

**앞서는 이유**

- 표가 나뉘어도 청크마다 표 제목과 열 이름이 남습니다. 숫자가 있는 줄만 읽어도 어느 행, 어느 열의 값인지 알 수 있습니다.
- 숫자 표를 본문과 섞지 않고, 되풀이되는 문서 이름과 제목을 짧게 줄여 같은 글자 수에 더 많은 표가 들어갑니다.
- 원본 읽기, 글자 대조, 검색을 Rust로 처리합니다. kordoc보다 약 6배 빠릅니다. Rust 없이 설치하면 222ms입니다.

**뒤지는 점**

- 변환만 하면 unhwp가 약 2.6배 빠릅니다. hwp-rag는 unhwp로 변환한 뒤 원본과 글자를 대조하고 표에 이름을 붙입니다.
- 줄마다 열 이름을 반복하므로 통계 보도자료의 전체 글자 수가 kordoc 자체 청크보다 약 20% 많습니다.
- kordoc은 PDF, DOCX, XLSX 등도 읽고, 배포용 HWP는 hwp-rag도 kordoc에 맡깁니다.

**읽을 때 주의할 점**

- 청크 규칙은 여기 없는 통계 보도자료 17개와 "공개 저장소 문서"를 보면서 정했습니다. 앞의 두 묶음은 규칙을 정하는 데 쓰지 않았습니다. "공개 저장소 문서"에서는 kordoc과 차이가 1%p 안팎이라 우열이 뚜렷하지 않습니다.
- 표 숫자를 키워드로 찾는 시험입니다. 임베딩 검색과 LLM 답변의 정확도, 본문 검색은 다른 파서와 비교하지 않았습니다.
- 본문 변환 자체는 unhwp가 합니다. 공개 벤치마크 [hwp-parser-bench](https://github.com/RionHwang0/hwp-parser-bench)의 합성 문서 26개에서 hwp-rag, unhwp, kordoc은 글자와 칸 위치가 모두 100%로 같았습니다. 이 부분은 hwp-rag의 장점이 아닙니다.

재현 방법과 전체 수치는 [benchmarks](benchmarks/README.md)에 있습니다.

## 어떤 도구를 쓰면 좋을까요

| 하려는 일 | 추천 |
|---|---|
| 답변의 숫자와 인용을 원문과 대조해야 하는 RAG | hwp-rag |
| 표를 자르지 않고 통째로 넘기기, PDF·DOCX·스캔 문서까지 처리 | [kordoc](https://github.com/chrisryugj/kordoc) |
| 빠른 마크다운 변환만 필요 | [unhwp](https://github.com/iyulab/unhwp) |
| 화면 표시나 편집 | [rhwp](https://github.com/edwardkim/rhwp) |

## 지원 공고문의 조건 후보

`--candidates`는 지원 대상, 예외 조건, 신청기간이 적힌 문단을 규칙으로 찾습니다. 빠뜨리지 않는 쪽에 맞춘 **1차 목록**이라 사람이나 LLM의 확인이 필요합니다.

공고문 11개에서 사람이 확정한 근거 173개로 재면 83.8%가 후보에 들었고, 후보 중 확정 근거와 겹친 비율은 30%였습니다. 이 정답 자료는 공개하지 않으므로 재현할 수 없는 참고 수치입니다.

## 한계

- 이미지 안의 글자, 암호가 걸린 문서, PDF는 읽지 못합니다.
- 배포용 HWP는 Node.js와 `npm install -g kordoc`이 있어야 읽습니다. 배포용으로 암호화된 HWPX는 읽지 못합니다.
- 제목 단계는 줄머리 기호(Ⅰ, 1., 가., □, ○ 등)로 추정하므로 기호가 없는 문서에서는 비어 있을 수 있습니다.

## 라이선스와 고지

코드는 [MIT 라이선스](LICENSE)입니다. unhwp(MIT)와 olefile(BSD)을 사용합니다. Rust 확장은 pyo3, roxmltree, zip, flate2, regex, memchr, unicode-general-category(모두 MIT 또는 Apache-2.0)를 씁니다. `tests/fixtures`의 문서는 hwp-parser-bench(MIT)에서 가져왔습니다.

본 제품은 한글과컴퓨터의 한글 문서 파일(.hwp) 공개 문서를 참고하여 개발하였습니다. 한글과컴퓨터와는 관계가 없는 독립 프로젝트입니다.

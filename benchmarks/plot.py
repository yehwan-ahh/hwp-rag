"""results.json으로 README의 그래프를 그린다. (matplotlib과 한글 글꼴 필요)"""
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager

HERE = Path(__file__).resolve().parent
INK, QUIET, GRID, MAIN, REST = "#191919", "#666666", "#e6e6e6", "#257de0", "#b9b9b9"
for name in ("Noto Sans CJK KR", "Malgun Gothic", "Apple SD Gothic Neo", "NanumGothic"):
    if any(f.name == name for f in font_manager.fontManager.ttflist):
        plt.rcParams["font.family"] = name
        break

data = json.loads((HERE / "results.json").read_text(encoding="utf-8"))
names = [n for n in data["statistics"]["methods"] if n not in ("hwp-rag 마크다운 + 일반 분할", "hwp-rag + TableIndex")]
stats, mixed = (f"{label} {len(data[k]['documents'])}개" for k, label in (("statistics", "통계 보도자료"), ("mixed", "여러 종류 문서")))
panels = [("statistics", "together", "같은 청크에 보존", stats), ("statistics", "same_line", "같은 줄에 보존", stats),
          ("statistics", "search", "검색 성공 ①", stats), ("mixed", "search", "검색 성공 ②", mixed)]

figure, axes = plt.subplots(1, 4, figsize=(13, 4.3), sharey=True, dpi=200)
figure.subplots_adjust(left=.165, right=.975, top=.72, bottom=.09, wspace=.16)
for axis, (kind, key, title, note) in zip(axes, panels):
    values = [data[kind]["methods"][n][key]["tables"] * 100 for n in names]
    axis.barh(range(len(names)), values, height=.56, color=[MAIN if n == "hwp-rag" else REST for n in names])
    for y, value in enumerate(values):
        axis.text(value + 2, y, f"{value:.1f}", va="center", fontsize=9.5, color=INK,
                  fontweight="bold" if names[y] == "hwp-rag" else "normal")
    axis.set_xlim(0, 114)
    axis.set_xticks([0, 50, 100], ["0", "50", "100%"], fontsize=8.5, color=QUIET)
    axis.set_yticks(range(len(names)), names, fontsize=9.5, color=INK)
    axis.set_ylim(len(names) - .5, -.5)
    axis.set_axisbelow(True)
    axis.grid(axis="x", color=GRID, linewidth=.8)
    axis.tick_params(length=0)
    for side in axis.spines.values():
        side.set_visible(False)
    axis.text(0, 1.13, title, transform=axis.transAxes, fontsize=11.5, fontweight="bold", color=INK)
    axis.text(0, 1.045, note, transform=axis.transAxes, fontsize=8.5, color=QUIET)
figure.text(.012, .935, "표 숫자의 맥락 보존 비교", fontsize=14.5, fontweight="bold", color=INK)
figure.text(.012, .878, "숫자가 행 이름, 열 이름과 함께 남는 비율. 검색은 상위 결과 2,400자 안에 셋이 함께 든 비율 · 표마다 낸 비율의 평균 · 높을수록 좋음",
            fontsize=9.5, color=QUIET)
out = HERE.parent / "docs" / "number_context.png"
out.parent.mkdir(exist_ok=True)
figure.savefig(out, facecolor="white")
print(out)

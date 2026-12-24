"""교육용 관측 표에서 다중 레이블 로지스틱 회귀를 학습하고 별도 사례에서 평가한다.

외부 라이브러리나 GPU 없이 같은 가중치를 다시 얻을 수 있도록 표준 라이브러리만 쓴다.
루트에서 python tools/train_diagnosis.py --check 로 동봉 모델과 결과를 비교한다.
"""
from __future__ import annotations

import argparse
import csv
from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if __package__ in ("", None):
    # 파일 경로로 직접 실행해도 루트의 app 패키지를 읽는다.
    sys.path.insert(0, str(ROOT))

from app.diagnosis import FACTS, HYPOTHESES, MODEL_ID, MODEL_PATH, _rank, _blocked

CASES = MODEL_PATH.with_name("cases.csv")
REPORT = MODEL_PATH.with_name("validation.json")
# 반복 횟수·학습률과 규제 계수를 고정한다. 검증 행은 최적화 반복에 넣지 않는다.
EPOCHS = 400
STEP = 1.5
PENALTY = 0.002


@dataclass(frozen=True)
class Case:
    """하나의 관측에서 동시에 확인할 항목이 여러 개일 수 있다."""
    group: str
    facts: tuple[str, ...]
    labels: tuple[str, ...]


def load_cases(path: Path = CASES) -> tuple[list[Case],list[Case]]:
    """같은 시나리오 그룹과 같은 관측 조합이 양쪽에 섞이지 않도록 검사한다."""
    groups: dict[str,str] = {}
    seen = set()
    sets: dict[str,list[Case]] = {"train":[], "holdout":[]}
    with path.open(encoding="utf-8-sig", newline="") as f:
        for line, row in enumerate(csv.DictReader(f),2):
            split, group = row["split"], row["scenario"]
            facts = tuple(sorted(row["facts"].split()))
            labels = tuple(sorted(row["labels"].split())) if row["labels"] != "-" else ()
            if split not in sets or not group or groups.setdefault(group,split) != split:
                raise ValueError(f"{line}행의 시나리오 분리를 확인하세요.")
            if (not facts or facts in seen or len(set(facts)) != len(facts)
                    or set(facts)-set(FACTS) or set(labels)-set(HYPOTHESES)
                    or len(set(labels)) != len(labels)):
                raise ValueError(f"{line}행의 중복 또는 알 수 없는 항목을 확인하세요.")
            seen.add(facts)
            sets[split].append(Case(group,facts,labels))
    if not sets["train"] or not sets["holdout"]:
        raise ValueError("학습 또는 평가 자료가 비어 있습니다.")
    return sets["train"], sets["holdout"]


def fit_label(data: list[Case], key: str) -> dict:
    """한 원인 후보에 대해 해당 여부를 학습한다. 각 관측은 사실들의 0/1 벡터다.

    희소한 양성 예시가 많은 음성 예시에 묻히지 않게 두 집단의 총 가중치를 같게 둔다.
    표시되는 점수는 이런 학습 집단의 영향도 받으므로 실제 원인 확률로 쓸 수 없다.
    """
    n_pos = sum(key in row.labels for row in data)
    n_neg = len(data)-n_pos
    if n_pos == 0 or n_neg == 0:
        raise ValueError(f"{key} 학습에 양성과 음성이 모두 필요합니다.")
    # 행마다 1인 위치만 기억한다. 절편은 신호가 없어도 항상 1로 취급한다.
    examples = [(case.facts, int(key in case.labels),
                 0.5 / (n_pos if key in case.labels else n_neg)) for case in data]
    weight = dict.fromkeys(FACTS, 0.0)
    bias = 0.0
    for _ in range(EPOCHS):
        # L2 규제는 개별 신호의 계수에 적용하며 절편에는 적용하지 않는다.
        grad = {fact: PENALTY * w for fact,w in weight.items()}
        db = 0.0
        for signals, answer, factor in examples:
            logit = bias + math.fsum(weight[s] for s in signals)
            error = (1/(1 + math.exp(-logit)) - answer) * factor
            db += error
            for s in signals:
                grad[s] += error
        bias -= STEP * db
        for s in weight:
            weight[s] -= STEP * grad[s]
    # 시스템별 부동소수점 오차가 파일 비교에 미치는 영향을 줄인다.
    return {key: round(w,8) for key,w in {"bias":bias,**weight}.items()}


def fit(data: list[Case]) -> dict:
    """검증 세트를 받지 않는 별도 함수에서 17개 분류기의 숫자 계수만 만든다."""
    source = json.dumps([(c.group, c.facts, c.labels) for c in data],separators=(",",":"))
    return {
        "id":MODEL_ID,
        "training_sha256":hashlib.sha256(source.encode()).hexdigest(),
        "training_rows":len(data), "epochs":EPOCHS, "step":STEP, "l2":PENALTY,
        "weights":{key: fit_label(data, key) for key in HYPOTHESES},
    }


def evaluate(data: list[Case], model: dict) -> dict:
    """점검 후보와 보류 결과를 모두 집계한다. 틀린 사례는 이름과 예상·실제 후보를 공개한다."""
    exact = hits = positives = empty = abstained = rule_exact = 0
    errors = []
    for case in data:
        # 비교선은 직접 증거가 있는 모든 후보를 순위 없이 반환한다. 공백·점검·충돌 때는
        # 양쪽에서 똑같이 보류해야 비교가 공정하므로 실제 모델과 같은 차단 절차를 쓴다.
        baseline = {k for k,(required,_,_) in HYPOTHESES.items()
                    if set(required.split()).intersection(case.facts)}
        if _blocked(set(case.facts)):
            baseline.clear()
        rule_exact += int(baseline == set(case.labels))
        out = _rank(case.facts, model)
        predicted = [r["key"] for r in out["candidates"]]
        if case.labels:
            positives += 1
            hits += int(bool(predicted) and predicted[0] in case.labels)
        else:
            empty += 1
            abstained += int(not predicted)
        if sorted(predicted) == list(case.labels):
            exact += 1
        else:
            errors.append({"group":case.group, "facts":case.facts,
                           "expected":case.labels, "predicted":predicted})
    return {
        "corpus":"synthetic teaching cases", "model":model["id"],
        "held_out_groups":sorted({case.group for case in data}),
        "rows":len(data), "exact_label_sets":exact, "gate_only_exact":rule_exact, "positive_rows":positives,
        "top1_in_expected":hits, "expected_abstentions":empty,
        "correct_abstentions":abstained, "mismatches":errors,
    }


def main() -> None:
    """파일을 새로 만들 때와 검증만 할 때의 경로를 분리한다."""
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("--check",action="store_true",help="파일 변경 없이 버전과 평가 결과 비교")
    options = args.parse_args()
    train, held = load_cases()
    model = fit(train)
    report = evaluate(held,model)
    for path, data in [(MODEL_PATH,model),(REPORT,report)]:
        encoded = json.dumps(data,ensure_ascii=False,indent=2,sort_keys=True) + "\n"
        if options.check:
            if path.read_text(encoding="utf-8") != encoded:
                raise SystemExit(f"동봉 결과와 다릅니다. {path.name}")
        else:
            path.write_text(encoded,encoding="utf-8",newline="\n")
    print(f"train={len(train)} | held_out={len(held)} | exact={report['exact_label_sets']} | "
          f"top1={report['top1_in_expected']}/{report['positive_rows']} | "
          f"abstention={report['correct_abstentions']}/{report['expected_abstentions']}")


if __name__ == "__main__":
    main()

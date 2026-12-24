"""외부 실습 결과를 읽기 전에 형식과 범위를 검사해 임의 문구나 비밀값 유입을 막는다."""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

# 프레임 수·파일 크기를 모두 제한한다. 부하가 큰 사용자 파일은 재생 DB에 넣지 않는다.
MAX_CAPTURE = 512 * 1024
MAX_FRAMES = 500
Code = Annotated[int, Field(ge=100, le=599)]
Quantity = Annotated[int, Field(ge=0, le=10_000_000)]


class Contract(BaseModel):
    """숫자 문자열을 숫자로 바꾸거나 모르는 필드를 조용히 버리지 않는다."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, allow_inf_nan=False)


class Stock(Contract):
    """시작 수량이 0인 별도 시험 품목 한 건만 입력한다. 운영 DB에 쓰지 않는다."""

    inbound: Quantity
    shipped: Quantity
    balance: Quantity

    @property
    def matches(self) -> bool:
        """출하 응답이 성공해도 최종 수량이 맞는지 독립적으로 계산한다."""
        return self.inbound - self.shipped == self.balance


class Sample(Contract):
    """t는 실험 시작 이후 경과한 ms다. HTTP 코드가 없으면 0 대신 null을 사용한다."""

    t: int = Field(ge=0, le=86_400_000)
    health: Code | None
    forecast: Code | None
    ai: Literal["ok", "refused", "timeout", "error", "unknown", "invalid"]
    stock: Stock | None
    control: Code | None = None
    phase: Literal["baseline", "denied", "short", "down", "recovery"] | None = None
    # 독립 검사에서 DB 접속 실패를 확인한 경우에만 사용한다.
    db_failed: bool = False
    stale: bool = False
    maintenance: bool = False

    @model_validator(mode="after")
    def coherent(self) -> Sample:
        """같은 시점에 서로 모순되는 가정을 받지 않는다."""
        if self.db_failed and self.health == 200:
            raise ValueError("DB 실패와 기본 점검 성공이 동시에 기록됐습니다.")
        if self.stale and self.maintenance:
            raise ValueError("수집 공백과 계획 점검은 구분해야 합니다.")
        return self


class Capture(Contract):
    """관측만 가져오고 원인·판정·설명은 동일한 로컬 규칙으로 다시 계산한다."""

    version: Literal[1]
    mode: Literal["wms-live", "wms-stub"]
    commit: str = Field(pattern="^[0-9a-f]{40}$")
    captured_at: str = Field(max_length=40, pattern=r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|\+00:00)$")
    frames: list[Sample] = Field(min_length=1, max_length=MAX_FRAMES)

    @field_validator("version", mode="before")
    @classmethod
    def int_version(cls, value):
        """JSON true는 숫자 1과 구분해야 한다."""
        if type(value) is not int:
            raise ValueError("버전은 정수여야 합니다.")
        return value

    @field_validator("captured_at")
    @classmethod
    def utc_time(cls, value: str) -> str:
        """존재하지 않는 날짜와 시간대 없는 시각을 거절한다."""
        if datetime.fromisoformat(value).utcoffset() != timedelta(0):
            raise ValueError("UTC 기준 시간이 필요합니다.")
        return value

    @field_validator("frames")
    @classmethod
    def chronological(cls, values: list[Sample]) -> list[Sample]:
        """역순이나 같은 시각의 반복 표본으로 복구 횟수가 부풀지 않도록 한다."""
        if any(a.t >= b.t for a, b in zip(values, values[1:])):
            raise ValueError("시각이 중복되거나 순서가 역전됐습니다.")
        return values


def unique_fields(pairs: list[tuple]) -> dict:
    """JSON의 같은 키가 두 번 나오면 마지막 값으로 덮어쓰는 대신 거절한다."""
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("중복 필드입니다.")
        result[key] = value
    return result


def read_capture(path: Path) -> Capture:
    """파일 크기를 넘기거나 잘못된 파일은 DB를 열기 전에 거부한다."""
    if not path.is_file():
        raise ValueError("실습 기록이 일반 파일이 아닙니다.")
    with path.open("rb") as stream:
        raw = stream.read(MAX_CAPTURE + 1)
    if len(raw) > MAX_CAPTURE:
        raise ValueError("실습 기록이 512 KiB를 넘었습니다.")
    try:
        return Capture.model_validate(json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique_fields))
    except (RecursionError, ValueError, OverflowError):
        # 파싱 예외에는 실제로 읽은 데이터가 포함될 수 있어 외부에 그대로 출력하지 않는다.
        raise ValueError("실습 기록의 형식, 시각 순서 또는 허용 범위를 확인하세요.") from None

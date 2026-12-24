"""연동 설정 파일의 허용 항목과 검증 규칙. 웹 화면에서 대상이나 인증 방식을 지정할 수 없다."""
from __future__ import annotations

import ipaddress
import json
from pathlib import Path
import re
from typing import Annotated, Literal

from pydantic import Field, TypeAdapter, field_validator, model_validator

from .schema import Contract, unique_fields

# 실제 비밀값은 JSON에 넣지 않는다. 서버 프로세스의 환경 변수 이름만 지정한다.
Env = Annotated[str, Field(pattern=r"^[A-Z_][A-Z0-9_]{1,79}$")]
Port = Annotated[int, Field(ge=1, le=65535)]
File = Annotated[str, Field(min_length=1, max_length=1024)]


def loopback(host: str) -> bool:
    """DNS 이름은 조회 결과가 바뀔 수 있으므로 명시한 루프백 IP만 로컬로 간주한다."""
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class Common(Contract):
    """서비스 이름은 화면과 이력에서 쓰인다. 비밀 정보나 주소 대신 공개 가능한 별칭을 쓴다."""
    name: str = Field(min_length=1, max_length=40, pattern=r"^[가-힣A-Za-z0-9 _.-]+$")
    interval: int = Field(default=30, ge=5, le=600)

    @field_validator("name")
    @classmethod
    def clean_name(cls, name):
        """앞뒤 공백이 달라 동일 대상이 두 번 등록되는 상황을 예방한다."""
        if name.strip() != name:
            raise ValueError("별칭 양끝의 공백을 제거하세요.")
        return name


class Host(Common):
    """설정 한 건은 한 서비스만 가리킨다. URL, 네트워크 범위, 임의 포트 목록을 받지 않는다."""
    host: str = Field(min_length=1, max_length=253)
    port: Port

    @field_validator("host")
    @classmethod
    def address(cls, host):
        """DNS 레이블과 IPv4·IPv6 단일 주소만 허용한다."""
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            if not all(re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", part)
                       for part in host.split(".")):
                raise ValueError("호스트 이름을 확인하세요.") from None
        else:
            if address.is_multicast or address.is_unspecified or "%" in host:
                raise ValueError("단일 서버 주소를 지정하세요.")
        return host


class Certificate(Host):
    """TLS 인증서의 체인과 만료 시점, 서버 이름을 확인한다."""
    kind: Literal["tls"]
    ca_file: File | None = None
    port: Port = 443
    warn_days: int = Field(default=30, ge=1, le=365)


class Web(Host):
    """인증서를 확인하는 HTTPS가 기본이다. 로컬 테스트만 평문 HTTP를 허용한다."""
    https: bool = True
    ca_file: File | None = None
    token_env: Env | None = None

    @model_validator(mode="after")
    def local_http(self):
        """암호화되지 않은 원격 전송과 적용되지 않는 CA 설정을 거절한다."""
        if not self.https and (not loopback(self.host) or self.ca_file):
            raise ValueError("로컬 실습 이외에는 HTTPS를 사용하세요.")
        return self


class Agent(Web):
    """전용 Agent는 루프백에서 실행해도 토큰이 필요하다."""
    kind: Literal["agent"]
    token_env: Env = "INFRASCOPE_AGENT_TOKEN"
    port: Port = 9128
    warn_pct: int = Field(default=90, ge=1, le=100)


class Prometheus(Web):
    """한 지표의 정확한 이름과 레이블 조건만 받아 즉시 조회한다."""
    kind: Literal["prometheus"]
    port: Port = 9090
    metric: str = Field(default="up", pattern=r"^[A-Za-z_:][A-Za-z0-9_:]{0,95}$")
    labels: dict[str, str] = Field(default_factory=dict, max_length=8)
    warn_above: float | None = None

    @field_validator("labels")
    @classmethod
    def exact_match(cls, labels):
        """레이블은 텍스트 일치만 지원한다. 전체 PromQL 문장은 입력받지 않는다."""
        for key, value in labels.items():
            if (not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]{0,63}", key) or key.startswith("__")
                    or not 1 <= len(value) <= 160 or not value.isprintable()):
                raise ValueError("레이블을 확인하세요.")
        return labels


class Docker(Web):
    """지정한 컨테이너 한 개만 조사한다. 원격 연결 시 제한된 프록시 또는 mTLS를 사용한다."""
    kind: Literal["docker"]
    port: Port = 2376
    container: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
    unix_socket: File | None = None
    client_cert: File | None = None
    client_key: File | None = None

    @model_validator(mode="after")
    def transport(self):
        """Unix 소켓과 네트워크 인증을 혼용해 연결 대상을 오해하지 않게 한다."""
        if self.unix_socket:
            if (not Path(self.unix_socket).is_absolute() or not loopback(self.host) or self.https
                    or self.token_env or self.client_cert or self.client_key or "port" in self.model_fields_set):
                raise ValueError("Unix 소켓은 로컬 전용입니다.")
        elif bool(self.client_key) != bool(self.client_cert) or (self.client_key and not self.https):
            raise ValueError("클라이언트 인증서를 확인하세요.")
        elif not loopback(self.host) and not (self.client_key or self.token_env):
            raise ValueError("원격 Docker는 인증된 연결이 필요합니다.")
        return self


class Postgres(Host):
    """접속 대상 단일 DB만 조회한다. SQL, DSN, 원격 평문 접속을 허용하지 않는다."""
    kind: Literal["postgres"]
    port: Port = 5432
    user: str = Field(pattern=r"^[a-zA-Z0-9_.-]{1,63}$")
    database: str = Field(pattern=r"^[a-zA-Z0-9_.-]{1,63}$")
    password_env: Env
    ca_file: File | None = None
    warn_ms: int = Field(default=800, ge=1, le=60000)


class Snmp(Host):
    """IF-MIB의 명시적인 인터페이스 번호 하나만 읽고 장비 탐색은 수행하지 않는다."""
    kind: Literal["snmpv3"]
    port: Port = 161
    user: str = Field(pattern=r"^[A-Za-z0-9_.-]{1,32}$")
    auth_env: Env
    priv_env: Env
    if_index: int = Field(ge=1, le=2147483647)

    @model_validator(mode="after")
    def explicit_ip(self):
        """UDP 전송 주소의 IP 버전을 확정하고 인증·암호화 비밀 변수 혼용을 막는다."""
        ipaddress.ip_address(self.host)
        if self.priv_env == self.auth_env:
            raise ValueError("인증과 암호화 변수는 분리하세요.")
        return self


class Syslog(Common):
    """수신할 로컬 주소와 메시지를 받을 송신자 IP를 각각 명시한다."""
    kind: Literal["syslog"]
    bind: str
    source: str
    port: Port = 5514

    @model_validator(mode="after")
    def exact_source(self):
        """임의 외부 호스트가 보낸 데이터를 사용하지 않는다. UDP 주소 검사는 인증을 대신하지 않는다."""
        for host in (self.bind, self.source):
            address = ipaddress.IPv4Address(host)
            if address.is_unspecified or address.is_multicast or int(address) == 0xffffffff:
                raise ValueError("단일 IPv4 주소를 지정하세요.")
        return self


Config = Annotated[Certificate | Agent | Prometheus | Docker | Postgres | Snmp | Syslog,
                   Field(discriminator="kind")]
ADAPTER = TypeAdapter(Annotated[list[Config], Field(min_length=1, max_length=16)])


def read_config(path: Path) -> list[Config]:
    """한 번만 읽고 크기·중복 키·중복 별칭·수신 소켓 충돌을 검사한다. 입력 원문은 출력하지 않는다."""
    try:
        if not path.is_file():
            raise ValueError
        with path.open("rb") as handle:
            raw = handle.read(65537)
        if len(raw) > 65536:
            raise ValueError
        values = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique_fields)
        configs = ADAPTER.validate_python(values, strict=True)
        listeners = [(c.bind, c.port) for c in configs if isinstance(c, Syslog)]
        if len({c.name.casefold() for c in configs}) != len(configs) or len(set(listeners)) != len(listeners):
            raise ValueError
        return configs
    except (ValueError, OSError, RecursionError, OverflowError):
        raise ValueError("연동 JSON 형식·주소·별칭과 중복 여부를 확인하세요. 항목 1~16개를 지원합니다.") from None

# 공식 Linux Python 이미지로 같은 소스를 Windows Docker Desktop과 Linux에서 실행한다.
FROM python:3.14-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /opt/infrascope

# 실제 실행·연동 패키지만 설치한다. 브라우저 자동화, 테스트 계정과 개발 도구는 필요 없다.
COPY requirements.txt requirements-connectors.txt ./
RUN python -m pip install --no-cache-dir --only-binary=:all: -r requirements.txt -r requirements-connectors.txt

# Docker가 빈 named volume을 처음 채울 때 DB 디렉터리의 소유권도 복사할 수 있게 준비한다.
# DB 잠금 파일과 임시 journal 생성은 /state 안에서만 이뤄진다.
RUN groupadd --gid 10001 scope && useradd --uid 10001 --gid scope --home-dir /state --no-create-home scope \
    && install -d -m 0700 -o scope -g scope /state && install -d -m 0755 /tls
ENV HOME=/state
COPY launcher.py ./
COPY app/ ./app/
COPY web/ ./web/
COPY data/wms-capture.json ./data/
COPY data/diagnosis/model.json ./data/diagnosis/
COPY data/knowledge/manual.json ./data/knowledge/

# 소스·정적 파일은 root가 소유하고 실제 서버는 일반 UID로 실행한다.
USER 10001:10001
EXPOSE 8443
ENTRYPOINT ["python", "launcher.py"]
CMD ["--db", "/state/history.sqlite3", "--no-browser", "--bind", "0.0.0.0", "--port", "8443", "--server-name", "localhost", "--tls-cert", "/tls/server.crt", "--tls-key", "/tls/server.key"]

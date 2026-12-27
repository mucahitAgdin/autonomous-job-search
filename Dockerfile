FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml .
COPY skills/ skills/
RUN pip install --no-cache-dir . && groupadd -g 10001 ajs && useradd -u 10001 -g ajs -M ajs && mkdir -p /state && chown 10001:10001 /state
ENV AJS_STATE=/state/state.sqlite PYTHONUNBUFFERED=1
USER 10001:10001
ENTRYPOINT ["ajs"]

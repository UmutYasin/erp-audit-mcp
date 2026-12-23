# syntax=docker/dockerfile:1

FROM python:3.13-slim AS build

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_CACHE_DIR=1 PIP_ROOT_USER_ACTION=ignore
WORKDIR /src
RUN pip install "build>=1.2"
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
COPY data ./data
RUN python -m build --wheel --outdir /dist
# The environment is filled from outside, so pip itself does not end up in it.
RUN python -m venv --without-pip /opt/venv \
    && pip --python /opt/venv/bin/python install /dist/*.whl


FROM python:3.13-slim

ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    ERP_AUDIT_DATA_DIR=/data

# /data exists even without a mount, otherwise the server could not start.
RUN useradd --system --uid 10001 --no-create-home --shell /usr/sbin/nologin auditor \
    && mkdir /data

COPY --from=build /opt/venv /opt/venv

USER 10001
WORKDIR /data

ENTRYPOINT ["erp-audit-mcp"]

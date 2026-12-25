# Halyard Cloud: the receiver, the follower and the commands are one image.
FROM python:3.13-slim AS build
# The range pyproject.toml gives for uv_build.
RUN pip install --no-cache-dir "uv>=0.11.7,<0.12"
WORKDIR /app
ENV UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
COPY README.md ./
COPY src src
RUN uv sync --locked --no-dev --no-editable

FROM python:3.13-slim
COPY --from=build /app/.venv /app/.venv
ENV PATH=/app/.venv/bin:$PATH
USER nobody
ENTRYPOINT ["halyard-cloud"]

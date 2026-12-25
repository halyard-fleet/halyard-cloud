# Halyard Cloud: the receiver, the follower and the commands are one image.

# The Python it is made from, which .env can change; .python-version is what
# the tests run on, and the two are kept the same.
ARG HALYARD_CLOUD_PYTHON_IMAGE=python:3.14-slim

FROM ${HALYARD_CLOUD_PYTHON_IMAGE} AS build
# The range pyproject.toml gives for uv_build.
RUN pip install --no-cache-dir "uv>=0.11.7,<0.12"
WORKDIR /app
ENV UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
COPY README.md ./
COPY src src
RUN uv sync --locked --no-dev --no-editable

FROM ${HALYARD_CLOUD_PYTHON_IMAGE}
COPY --from=build /app/.venv /app/.venv
ENV PATH=/app/.venv/bin:$PATH
USER nobody
ENTRYPOINT ["halyard-cloud"]

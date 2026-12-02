# OS tag is intentionally documented as non-hermetic; pin its digest for production.
FROM python:3.12-slim AS builder
WORKDIR /build
COPY requirements-dev.lock ./
RUN pip install --no-cache-dir --require-hashes -r requirements-dev.lock
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN python -m build --wheel --no-isolation

FROM python:3.12-slim
COPY requirements.lock /tmp/requirements.lock
RUN pip install --no-cache-dir --require-hashes -r /tmp/requirements.lock
COPY --from=builder /build/dist/*.whl /tmp/
RUN pip install --no-cache-dir --no-deps /tmp/*.whl && useradd --create-home --uid 10001 lab
USER lab
WORKDIR /home/lab
ENTRYPOINT ["edge-lab"]
CMD ["demo", "--workdir", "/home/lab/demo"]

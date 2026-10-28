# Multi-stage build. VARIANT selects a code-regression snapshot, e.g.
#   docker build --build-arg VARIANT=v1.1.0 --build-arg APP_VERSION=1.1.0 .
# With no VARIANT the image is the current (correct) code.
FROM python:3.12-slim AS deps
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir --prefix=/install -r requirements.txt

FROM python:3.12-slim
ARG APP_VERSION=1.0.0
ARG VARIANT=""
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    APP_VERSION=${APP_VERSION} \
    PORT=8000
WORKDIR /srv
COPY --from=deps /install /usr/local
COPY payments_api ./payments_api
COPY variants ./variants
RUN if [ -n "$VARIANT" ]; then \
        test -d "variants/$VARIANT" || (echo "unknown VARIANT=$VARIANT" && exit 1); \
        cp -r "variants/$VARIANT/." ./payments_api/; \
    fi && rm -rf variants
RUN useradd --uid 10001 --no-create-home appuser
USER 10001
EXPOSE 8000
CMD ["uvicorn", "payments_api.main:app", "--host", "0.0.0.0", "--port", "8000"]

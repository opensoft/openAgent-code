FROM python@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64 AS install
COPY wheels/ /wheels/
COPY requirements.txt candidate.txt /build/
RUN python -m pip --disable-pip-version-check install --no-index --no-cache-dir --no-compile \
        --require-hashes --find-links=/wheels --target /app \
        -r /build/requirements.txt -r /build/candidate.txt && \
    python -m pip --disable-pip-version-check install --no-index --no-cache-dir --no-compile \
        --no-deps --target /app /wheels/openagent_pilot-*.whl && \
    PYTHONPATH=/app python -m pip --disable-pip-version-check check
FROM python@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64
COPY --from=install /app/ /app/
ENV PYTHONPATH=/app PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
USER 10001:10001
HEALTHCHECK --interval=15s --timeout=4s --start-period=10s --retries=2 CMD ["python","-c","import http.client; c=http.client.HTTPConnection('127.0.0.1',8080,timeout=2); c.request('GET','/health/live'); raise SystemExit(c.getresponse().status!=200)"]
ENTRYPOINT ["python","-m","openagent_pilot.service"]
CMD ["serve"]

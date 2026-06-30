# AgentCore Runtime container — AG-UI protocol on uvicorn/FastAPI.
# Built as an LINUX_ARM64 CDK Docker asset; bootstrapped to AgentCore by the
# alpha L2 Runtime construct in src/constructs/agentcore-construct.ts.
FROM public.ecr.aws/docker/library/python:3.12-slim

RUN apt-get update && \
    apt-get install -y --no-install-recommends gcc g++ python3-dev && \
    apt-get clean && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY src/ ./src/
COPY vendor/ ./vendor/
COPY agentcore_runtime.py .

# vendor/ holds a patched ag_ui_strands (STATE_SNAPSHOT merge fix); it
# must precede site-packages so the vendored package wins over any
# transitively-installed copy.
ENV PYTHONPATH="/app/vendor:/app:/app/src"
ENV AWS_DEFAULT_REGION=us-east-1
ENV OTEL_SERVICE_NAME=email-marketing-agentcore-runtime
ENV OTEL_PYTHON_LOGGING_AUTO_INSTRUMENTATION_ENABLED=true

EXPOSE 8080

# uvicorn binds to 0.0.0.0:8080 — required by AgentCore Runtime AGUI.
# opentelemetry-instrument wraps uvicorn so OTEL/X-Ray spans propagate.
CMD ["opentelemetry-instrument", "uvicorn", "agentcore_runtime:app", "--host", "0.0.0.0", "--port", "8080", "--workers", "1"]

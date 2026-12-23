FROM --platform=linux/arm64 python:3.13-slim

WORKDIR /app

RUN pip install --upgrade "boto3>=1.44.19" "botocore>=1.44.19" \
 && pip install "mcp>=2.1.1" \
 && pip install "PyYAML>=6.0" \
 && pip install "cryptography>=42.0.0" \
 && pip install "PyJWT[crypto]>=2.8.0" \
 && pip install "aws-opentelemetry-distro>=0.10.0"

ENV PYTHONPATH=/app
ENV AWS_CONTEXT_CONFIG=/app/config.json

EXPOSE 8000

COPY . .

CMD ["opentelemetry-instrument", "python", "-m", "mcp_server_agentic_work_context"]

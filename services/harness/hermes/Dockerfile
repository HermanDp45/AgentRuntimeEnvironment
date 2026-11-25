FROM nousresearch/hermes-agent:v0.23.4@sha256:ef0650d523ee1b5ab32c779acabc446d9936869a9932591553688a62bcf0c42f
USER root
RUN mkdir -p /bridge && chown 10001:10001 /bridge
COPY services/harness/hermes/worker.py /app/worker.py
USER 10001:10001
ENV PYTHONPATH=/opt/hermes PYTHONDONTWRITEBYTECODE=1
ENTRYPOINT ["/opt/hermes/.venv/bin/python", "/app/worker.py"]

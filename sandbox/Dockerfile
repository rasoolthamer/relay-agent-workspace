FROM python:3.13-slim
COPY job.py /opt/relay/job.py
USER 65532:65532
ENTRYPOINT ["/usr/local/bin/python", "-I", "/opt/relay/job.py"]

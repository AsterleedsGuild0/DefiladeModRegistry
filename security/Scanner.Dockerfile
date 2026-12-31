FROM python:3.13-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends clamav clamav-freshclam ca-certificates && rm -rf /var/lib/apt/lists/*
WORKDIR /opt/registry
COPY scan-requirements.txt ./
RUN python -m pip install --no-cache-dir --require-hashes -r scan-requirements.txt
COPY tools/inspectors.py tools/scanner.py ./tools/
COPY security/yara-rules ./security/yara-rules
RUN freshclam --stdout && clamscan --version
ENV PYTHONDONTWRITEBYTECODE=1
USER 65534:65534
ENTRYPOINT ["python", "-m", "tools.scanner", "/input.zip"]

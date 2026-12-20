FROM python:3.13-slim-bookworm
LABEL org.opencontainers.image.source="https://github.com/eekdood/wavelog-adif-exporter" \
      org.opencontainers.image.licenses="MIT"
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 TZ=UTC
RUN groupadd -g 10001 exporter && useradd -u 10001 -g exporter -M exporter \
    && mkdir /exports && chown exporter:exporter /exports
WORKDIR /app
COPY exporter.py .
USER 10001:10001
HEALTHCHECK --interval=60s --timeout=10s --start-period=120s CMD ["python", "/app/exporter.py", "health"]
ENTRYPOINT ["python", "/app/exporter.py"]
CMD ["daemon"]

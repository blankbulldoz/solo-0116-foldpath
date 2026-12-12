FROM python:3.12-slim-bookworm
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
COPY foldpath foldpath
COPY web web
COPY examples examples
COPY tests tests
RUN python -m compileall -q foldpath examples tests
EXPOSE 8765
CMD ["python", "-m", "foldpath", "--demo", "/demo", "--host", "0.0.0.0"]

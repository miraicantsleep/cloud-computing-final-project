FROM python:3.12-alpine

WORKDIR /app

ARG APP_VERSION=dev
ENV APP_VERSION=$APP_VERSION \
    PORT=80 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN pip install --no-cache-dir pg8000==1.31.8

COPY app.py store.py ui.html ./

EXPOSE 80

HEALTHCHECK --interval=15s --timeout=3s --retries=3 \
  CMD python3 -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:' + os.environ.get('PORT', '80') + '/health', timeout=2)"

CMD ["python3", "/app/app.py"]

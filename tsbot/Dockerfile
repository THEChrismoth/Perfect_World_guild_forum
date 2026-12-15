# Бот TeamSpeak — отдельный сервис, только стандартная библиотека Python.
FROM python:3.13-alpine AS base

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app
COPY tsbot/ tsbot/
# Конфиг по умолчанию; в docker-compose.yml поверх него монтируется tsbot/channels.json,
# чтобы правки применялись без пересборки образа.
COPY channels.json channels.json

CMD ["python", "-m", "tsbot", "run"]

FROM base AS external
RUN apk add --no-cache openssh-client-default openssh-client-common

FROM base AS builtin

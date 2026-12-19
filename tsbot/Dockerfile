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

FROM node:24-alpine AS voice
WORKDIR /voice
COPY voice/package*.json ./
RUN npm ci --ignore-scripts --no-audit --no-fund

FROM base AS external
RUN apk add --no-cache libstdc++ openssh-client-default openssh-client-common
COPY --from=voice /usr/local/bin/node /usr/local/bin/node
COPY --from=voice /voice /app/voice
COPY voice/client.mjs voice/resolver.mjs /app/voice/


FROM base AS builtin

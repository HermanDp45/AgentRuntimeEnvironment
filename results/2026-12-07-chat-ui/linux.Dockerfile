# Qt-тесты на платформе CI: Ubuntu 24.04, offscreen, uv 0.12.12 и версии из uv.lock.
# Сборка и запуск — в README.md этого каталога.
FROM ghcr.io/astral-sh/uv:0.12.12@sha256:73d2665b478d8fa2de1cf105c6841f8e9cb6b09e568fc7700440c09f8fcd7ac4 AS uv
FROM ubuntu:24.04@sha256:168a88cc61bdd95c8f871e3903d4e0a525e340c2b28a70dadd6d1503ecc7c391
COPY --from=uv /uv /uvx /usr/local/bin/
# На раннере GitHub эти библиотеки и шрифты уже стоят; в чистом образе Qt без них не стартует.
RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates libgl1 libegl1 libopengl0 libxkbcommon0 libglib2.0-0 libdbus-1-3 \
        fontconfig fonts-liberation fonts-liberation2 fonts-dejavu-core fonts-ubuntu \
        fonts-freefont-ttf \
    && rm -rf /var/lib/apt/lists/*
# Каталог репозитория монтируется только на чтение: окружение и кэш uv живут в контейнере.
ENV UV_PROJECT_ENVIRONMENT=/venv UV_CACHE_DIR=/uv-cache UV_LINK_MODE=copy \
    PYTHONDONTWRITEBYTECODE=1 QT_QPA_PLATFORM=offscreen
WORKDIR /src

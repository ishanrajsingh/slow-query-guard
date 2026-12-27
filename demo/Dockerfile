FROM postgres:18-alpine
RUN apk add --no-cache python3 && python3 -m venv /opt/app && install -d -o postgres /srv/pg
WORKDIR /srv/slowguard
COPY pyproject.toml README.md ./
COPY src src
RUN /opt/app/bin/pip install --no-cache-dir '.[demo]'
COPY demo demo
COPY examples/shop examples/shop
ENV PGDATA=/srv/pg/data SLOWGUARD_SANDBOX=postgresql://postgres@/postgres?host=/tmp
USER postgres
RUN initdb --auth=trust --no-sync --encoding=UTF8 >/dev/null
EXPOSE 8080
HEALTHCHECK --interval=30s --start-period=20s CMD wget -qO- http://127.0.0.1:8080/healthz || exit 1
ENTRYPOINT ["sh", "demo/start.sh"]

FROM debian:bookworm-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends icecast2 gettext-base wget \
    && rm -rf /var/lib/apt/lists/*

COPY icecast.xml.template /etc/icecast2/icecast.xml.template
COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh \
    && useradd -r -s /usr/sbin/nologin icecast \
    && mkdir -p /var/log/icecast2 && chown -R icecast:icecast /var/log/icecast2 /etc/icecast2

USER icecast
EXPOSE 8000
ENTRYPOINT ["/entrypoint.sh"]

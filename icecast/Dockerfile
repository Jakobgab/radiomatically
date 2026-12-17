FROM debian:bookworm-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends icecast2 gettext-base wget \
    && rm -rf /var/lib/apt/lists/*

COPY icecast.xml.template /etc/icecast2/icecast.xml.template
COPY entrypoint.sh /entrypoint.sh

# Das Debian-Paket icecast2 legt Gruppe (und je nach Version User) "icecast"
# selbst an: useradd darf dann nur noch den User in die BESTEHENDE Gruppe
# legen - eine neue Gruppe icecast gibt es naemlich schon (exit 9).
RUN chmod +x /entrypoint.sh \
    && id icecast >/dev/null 2>&1 \
       || useradd -r -s /usr/sbin/nologin -g icecast icecast \
    && mkdir -p /var/log/icecast2 \
    && chown -R icecast:icecast /var/log/icecast2 /etc/icecast2

USER icecast
EXPOSE 8000
ENTRYPOINT ["/entrypoint.sh"]

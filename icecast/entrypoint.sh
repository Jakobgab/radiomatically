#!/bin/sh
set -eu

: "${ICECAST_SOURCE_PASSWORD:?missing}"
: "${ICECAST_RELAY_PASSWORD:?missing}"
: "${ICECAST_ADMIN_PASSWORD:?missing}"
: "${ICECAST_HOSTNAME:=jakob-services}"

envsubst < /etc/icecast2/icecast.xml.template > /etc/icecast2/icecast.xml
chmod 600 /etc/icecast2/icecast.xml

exec icecast2 -c /etc/icecast2/icecast.xml

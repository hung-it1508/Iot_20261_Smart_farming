#!/bin/sh
set -eu
# Bind mounts keep host permissions. Copy only the service's own key to tmpfs.
if [ "$1" = broker ]; then
    chmod 0755 /run/garden
    install -d -o mosquitto -m 0700 /run/garden/tls
    install -o mosquitto -m 0600 /run/secrets/broker.* /run/garden/tls/
    install -o mosquitto -m 0600 /run/secrets/passwd /run/garden/passwd
    cp /srv/acl /srv/mosquitto.conf /run/garden/
    cd /run/garden
    exec gosu mosquitto mosquitto -c mosquitto.conf
fi
install -d -m 0700 -o garden /app/infra/mosquitto/config/tls
install -m 0600 -o garden /run/secrets/backend.* /run/secrets/ca.crt /app/infra/mosquitto/config/tls/
exec gosu garden python run_backend.py

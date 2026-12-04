#!/bin/sh
# First-time Printport setup: creates .env, the database password and the camera config.
# Safe to re-run: existing files are never overwritten.
set -eu
cd "$(dirname "$0")"
umask 077
[ -f .env ] || { cp env.example .env; echo "Created .env — review PRINTPORT_PUBLIC_URL before starting."; }
mkdir -p secrets
chmod 0700 secrets
if [ ! -s secrets/db_password ]; then
  # Readable inside the containers (they run as non-root users); the 0700 directory
  # keeps other host users out.
  ( umask 022; head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n' > secrets/db_password )
  echo "Generated secrets/db_password."
fi
# The camera relay runs as an unprivileged user (10003), so its configuration must be world-readable. If you
# add camera passwords to it, use: chgrp 10003 go2rtc.yaml && chmod 640 go2rtc.yaml
[ -f go2rtc.yaml ] || ( umask 022; cp go2rtc.example.yaml go2rtc.yaml )
echo
echo "Next: docker compose up -d"
echo "Then open PRINTPORT_PUBLIC_URL and enter the setup code:"
echo "  docker compose exec printport cat /var/lib/printport/secrets/setup-code"

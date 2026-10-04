#!/bin/bash
set -e
service postgresql start
su - postgres -c "psql -c \"ALTER USER postgres WITH PASSWORD 'shopdeck';\""
su - postgres -c "psql -tc \"SELECT 1 FROM pg_database WHERE datname = 'shopdeck'\" | grep -q 1 || psql -c \"CREATE DATABASE shopdeck;\""
CONF=$(ls /etc/postgresql/*/main/postgresql.conf | head -n 1)
HBA=$(ls /etc/postgresql/*/main/pg_hba.conf | head -n 1)
sed -i "s/#listen_addresses = 'localhost'/listen_addresses = '*'/" "$CONF"
echo "host all all 0.0.0.0/0 md5" >> "$HBA"
echo "host all all ::0/0 md5" >> "$HBA"
service postgresql restart
echo "Postgres configured and running successfully!"

#!/usr/bin/env bash
set -euo pipefail
pkill -f 'manage.py runserver 0.0.0.0:8000 --noreload' || true
pkill -f 'manage.py runserver 127.0.0.1:8000' || true
echo 'Django server stop requested.'

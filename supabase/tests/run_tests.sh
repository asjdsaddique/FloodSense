#!/usr/bin/env bash
# Runs the 3 setup files and all SQL checks on a LOCAL PostgreSQL 16 with PostGIS (never on a real Supabase project).
# Usage:  createdb floodsense_test && bash supabase/tests/run_tests.sh floodsense_test
set -e
DB="${1:-floodsense_test}"; cd "$(dirname "$0")/.."
P="psql -d $DB -X -q"
$P -c "create extension if not exists pgcrypto"
$P -f tests/00_supabase_stub.sql                 # stand-in for Supabase's auth and storage schemas
for f in 1_setup.sql 2_rls.sql 3_seed.sql; do $P -v ON_ERROR_STOP=1 -f $f; echo "OK  $f"; done
for t in tests/01_security_tests.sql tests/02_sharing_tests.sql tests/03_operations_tests.sql; do $P -f $t; done
echo "Lines starting ERR: are expected denials (the security rules saying no)."

#!/usr/bin/env bash
# End-to-end smoke test on one machine (CPU is fine).
# Usage: tests/run_local_test.sh path/to/small_protein.pdb
# Needs: server requirements + worker packages (openmm, pdbfixer, mdtraj, matplotlib) in the same Python.
set -euo pipefail
PDB="${1:?give a small protein PDB file}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
WORK="$(mktemp -d)"
PORT="${PORT:-8765}"
export MDLAB_DATA_DIR="$WORK/data" MDLAB_SECRET=test-secret MDLAB_WORKER_TOKEN=test-token
export MDLAB_ADMIN_EMAIL=admin@test.local MDLAB_ADMIN_PASSWORD=adminpass123
export MDLAB_SERVER="http://127.0.0.1:$PORT" MDLAB_WORKER_DIR="$WORK/worker"
(cd "$ROOT/server" && exec python3 -m uvicorn app:app --port "$PORT" >"$WORK/server.log" 2>&1) &
SRV=$!
trap 'kill $SRV 2>/dev/null || true' EXIT
for i in $(seq 30); do curl -sf "$MDLAB_SERVER/healthz" >/dev/null && break; sleep 1; done

csrf() { curl -s -b "$1" -c "$1" "$MDLAB_SERVER$2" | grep -o 'name="csrf" value="[^"]*"' | head -1 | sed 's/.*value="//;s/"//'; }
S="$WORK/student.txt"; A="$WORK/admin.txt"
curl -s -b "$S" -c "$S" -o /dev/null --form-string csrf="$(csrf "$S" /signup)" \
  --form-string email=student@test.local --form-string name=Student --form-string password=studentpass1 \
  "$MDLAB_SERVER/signup"
JOB=$(curl -s -b "$S" -c "$S" -o /dev/null -w '%{redirect_url}' \
  --form-string csrf="$(csrf "$S" /submit)" --form-string name=smoke --form-string system_type=protein \
  -F "protein_file=@$PDB" --form-string timestep_fs=4 --form-string equil_ns=0.02 \
  --form-string prod_ns=0.05 --form-string save_ps=1 --form-string min_steps=500 \
  "$MDLAB_SERVER/submit" | sed 's#.*/jobs/##')
echo "submitted job $JOB"
(cd "$ROOT/worker" && python3 worker.py --name smoke --platform CPU --once)
curl -s -b "$S" "$MDLAB_SERVER/api/jobs/$JOB/status"; echo
[ "$(curl -s -o /dev/null -w '%{http_code}' -b "$S" "$MDLAB_SERVER/admin")" = 404 ] && echo "student cannot see /admin: ok"
curl -s -b "$A" -c "$A" -o /dev/null --form-string csrf="$(csrf "$A" /login)" \
  --form-string email="$MDLAB_ADMIN_EMAIL" --form-string password="$MDLAB_ADMIN_PASSWORD" "$MDLAB_SERVER/login"
curl -s -b "$A" "$MDLAB_SERVER/api/admin/stats"; echo
echo "work folder: $WORK"

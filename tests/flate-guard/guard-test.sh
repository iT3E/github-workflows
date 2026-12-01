#!/usr/bin/env bash
# Tests the fetch retry of actions/setup-flate/flate-guard with a fake flate
# and a fake sleep: each run of the fake takes the next outcome of its
# script (ok, a fetch failure with a status, or a failure that is not a
# fetch), and the fake sleep records each backoff.
#
#   tests/flate-guard/guard-test.sh [path/to/flate-guard]
#
# Needs bash only.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
guard="${1:-$here/../../actions/setup-flate/flate-guard}"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
mkdir -p "$work/bin"

# The fake flate: the next line of $FAKE_SCRIPT is this run's outcome.
cat >"$work/bin/flate" <<'FAKE'
#!/usr/bin/env bash
n=$(( $(cat "$FAKE_COUNT" 2>/dev/null || echo 0) + 1 ))
echo "$n" >"$FAKE_COUNT"
outcome="$(sed -n "${n}p" "$FAKE_SCRIPT")"
echo "run ${n}"
case "$outcome" in
  ok)
    echo "  ✓ 2 passed"
    exit 0 ;;
  fetch-*)
    for code in ${outcome#fetch-}; do
      echo "  ⊘  HelmRelease     example/app  blocked by example/app: failed to fetch https://example.invalid/app-1.0.0.tgz : ${code}"
    done
    echo "  ✗ 1 passed · 1 blocked"
    exit 1 ;;
  stderr-*)
    echo "time=x level=ERROR msg=\"failed to fetch https://example.invalid/app-1.0.0.tgz : ${outcome#stderr-}\"" >&2
    echo "time=x level=DEBUG msg=fetching" >&2
    exit 1 ;;
  schema)
    echo "  ✗  HelmRelease     example/app  values don't meet the schema"
    exit 1 ;;
  hang)
    echo "failed to fetch https://example.invalid/app-1.0.0.tgz : 618"
    exec /bin/sleep 30 ;;
esac
echo "no outcome for run ${n}" >&2
exit 2
FAKE
# The fake sleep: the guard's one-second polls sleep a little; a backoff
# is recorded.
cat >"$work/bin/sleep" <<'FAKE'
#!/usr/bin/env bash
if [ "$1" = 1 ]; then exec /bin/sleep 0.02; fi
echo "$1" >>"$FAKE_SLEEPS"
FAKE
chmod +x "$work/bin/flate" "$work/bin/sleep"

failures=0
# check NAME SCRIPT WANT_RC WANT_RUNS WANT_SLEEPS
check() {
  local name="$1" script="$2" want_rc="$3" want_runs="$4" want_sleeps="$5" rc=0 out
  local dir="$work/$name"
  mkdir -p "$dir"
  tr ' _' '\n ' <<<"$script" >"$dir/script"
  out="$(PATH="$work/bin:$PATH" RENDER_TIMEOUT=2s RENDER_ATTEMPTS="${ATTEMPTS:-2}" FAKE_SCRIPT="$dir/script" FAKE_COUNT="$dir/count" \
    FAKE_SLEEPS="$dir/sleeps" RUNNER_TEMP="$dir" "$guard" test all -p example 2>"$dir/stderr")" || rc=$?
  local runs sleeps
  runs="$(cat "$dir/count")"
  sleeps=""
  [ -f "$dir/sleeps" ] && sleeps="$(tr '\n' ' ' <"$dir/sleeps" | sed 's/ $//')"
  # Only the last run's output.
  local printed
  printed="$(grep -c '^run ' <<<"$out" || true)"
  if [ "$rc" != "$want_rc" ] || [ "$runs" != "$want_runs" ] || [ "$sleeps" != "$want_sleeps" ] \
    || [ "$printed" != 1 ] || ! grep -qx "run ${runs}" <<<"$out"; then
    echo "FAIL ${name}: rc ${rc} (want ${want_rc}), runs ${runs} (want ${want_runs}), sleeps '${sleeps}' (want '${want_sleeps}'), printed runs ${printed}"
    sed 's/^/  | /' "$dir/stderr"
    failures=$(( failures + 1 ))
  else
    echo "ok   ${name}"
  fi
}

check "ok at once"                  "ok"                              0 1 ""
check "618 then ok"                 "fetch-618 ok"                    0 2 "10"
check "429 then ok"                 "fetch-429 ok"                    0 2 "10"
check "502 twice then ok"           "fetch-502 fetch-502 ok"          0 3 "10 30"
check "503 on every try"            "fetch-503 fetch-503 fetch-503"   1 3 "10 30"
check "404 fails at once"           "fetch-404 ok"                    1 1 ""
check "a 404 with a 618 fails"      "fetch-404_618 ok"                1 1 ""
check "618 then 404 stops"          "fetch-618 fetch-404 ok"          1 2 "10"
check "not a fetch fails at once"   "schema ok"                       1 1 ""
check "618 in the log is retried"   "stderr-618 ok"                   0 2 "10"
check "403 in the log fails"        "stderr-403 ok"                   1 1 ""
# A hang is retried by the hang guard, not by the fetch retry, and every
# attempt hung ends the run with 124.
check "a hang then ok"              "hang ok"                         0 2 ""
ATTEMPTS=1 check "hung on every attempt"  "hang ok"                   124 1 ""

# The last run's stderr only, without debug lines.
dir="$work/618 in the log is retried"
if grep -q 'level=DEBUG' "$dir/stderr" || [ "$(grep -c 'failed to fetch' "$dir/stderr")" != 0 ]; then
  echo "FAIL stderr: a debug line or an earlier run's error was printed"
  failures=$(( failures + 1 ))
fi
grep -q 'trying again in 10 s' "$dir/stderr" || { echo "FAIL stderr: no retry warning"; failures=$(( failures + 1 )); }

if (( failures )); then
  echo "${failures} failed"
  exit 1
fi
echo "all passed"

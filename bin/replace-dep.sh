#!/usr/bin/env bash
# Replace one or more bundled libraries of the Hazelcast Enterprise jar with newer versions,
# re-shaded with exactly the same relocation the vendor used, and verify the result.
#
#   bin/replace-dep.sh [--label NAME] [--no-smoke] groupId:artifactId:newVersion[@relocation.prefix] ...
#
# Examples
#   bin/replace-dep.sh org.json:json:20261213
#   bin/replace-dep.sh com.fasterxml.jackson.core:jackson-core:2.21.0@com.hazelcast.shaded
#   HZ_VERSION=5.5.7 bin/replace-dep.sh org.snakeyaml:snakeyaml-engine:2.10
#
# '@prefix' picks one copy when a library is bundled more than once (jackson-core is relocated
# under both com.hazelcast.shaded and com.hazelcast.license.shaded). Without it every copy is replaced.
#
# Steps
#   1. plan     generate a Maven reactor under build/repack-<label>/ (see tools/hzjar.py plan)
#                 relocated-N : maven-shade-plugin relocates the NEW library like the vendor did
#                 repackaged  : maven-shade-plugin merges the vendor jar minus the old library + relocated-N
#   2. build    mvn package
#   3. diff     only the replaced library (and its metadata) may differ from the vendor jar
#   4. linkage  every reference from Hazelcast (and the other bundled libs) into the new library,
#               and from the new library to the rest of the jar, must resolve: missing classes / methods / fields = binary incompatibility
#   5. list     re-run the dependency listing on the new jar
#   6. smoke    start a member + client from the new jar (bin/smoke-test.sh), needs HZ_LICENSEKEY
# The result is written to out/hazelcast-enterprise-<version>-<label>.jar
source "$(dirname "$0")/common.sh"

LABEL=""
SMOKE=1
SPECS=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    --label) LABEL="$2"; shift 2 ;;
    --no-smoke) SMOKE=0; shift ;;
    -h|--help) sed -n '2,25p' "$0"; exit 0 ;;
    *) SPECS+=("$1"); shift ;;
  esac
done
[[ ${#SPECS[@]} -gt 0 ]] || { sed -n '2,25p' "$0"; exit 2; }

JAR="$(resolve_hz_jar)"
if [[ -z "$LABEL" ]]; then
  # the @prefix is part of the name: the same version under two prefixes gives two different jars
  LABEL=$(printf '%s\n' "${SPECS[@]}" | sed -E 's/@com\.hazelcast\./-/; s/@/-/; s/^[^:]+:([^:]+):(.*)$/\1-\2/' | paste -sd_ -)
fi
mkdir -p "$ROOT/build"
WORK="$ROOT/build/repack-$LABEL"
FINAL_NAME="hazelcast-enterprise-repackaged"

echo "== 1. plan: ${SPECS[*]}  (input: $JAR)"
"${HZJAR[@]}" plan "$JAR" "${SPECS[@]}" --out "$WORK" --final-name "$FINAL_NAME" > "$WORK.plan.log" 2>&1 \
  || { cat "$WORK.plan.log"; exit 1; }
HZV=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["hazelcast_version"])' "$WORK/plan.json")
python3 - "$WORK/plan.json" <<'PY'
import json, sys
m = json.load(open(sys.argv[1]))
for r in m["replaced"]:
    print(f"   {r['g']}:{r['a']}  {r['old']} -> {r['new']}  under {r['prefix'].replace('/', '.').rstrip('.')}"
          f"  ({r['removed_entries']} vendor entries removed)")
for w in m["warnings"]:
    print("   WARNING: " + w)
PY

echo "== 2. build: mvn package (log: $WORK/build.log)"
if ! mvn -B -f "$WORK/pom.xml" package > "$WORK/build.log" 2>&1; then
  grep -E 'ERROR|BUILD' "$WORK/build.log" | head -40
  exit 1
fi
grep -E 'WARNING\] .*(overlapping|duplicate)' "$WORK/build.log" | head -10 || true

mkdir -p "$ROOT/out"
OUT="$ROOT/out/hazelcast-enterprise-$HZV-$LABEL.jar"
cp "$WORK/repackaged/target/$FINAL_NAME.jar" "$OUT"
echo "   -> $OUT"

echo "== 3. diff against the vendor jar"
ALLOWED=()
while IFS= read -r a; do ALLOWED+=(--allowed "$a"); done < <(python3 -c '
import json,sys
for a in json.load(open(sys.argv[1]))["diff_allowed"]: print(a)' "$WORK/plan.json")
DIFF_OK=0
"${HZJAR[@]}" diff "$JAR" "$OUT" "${ALLOWED[@]}" --json "$WORK/diff.json" || DIFF_OK=1

echo "== 4. linkage check (only findings that the vendor jar does not already have)"
TARGETS=()
while IFS= read -r t; do TARGETS+=(--target "$t"); done < <(python3 -c '
import json,sys
for t in json.load(open(sys.argv[1]))["linkage_targets"]: print(t)' "$WORK/plan.json")
LINK_OK=0
"${HZJAR[@]}" linkage "$OUT" "${TARGETS[@]}" --baseline "$JAR" --json "$WORK/linkage.json" || LINK_OK=1

echo "== 5. dependency listing of the repackaged jar"
"${HZJAR[@]}" list "$OUT" --json "$WORK/deps-after.json" 2>/dev/null | sed -n '/^artifact/,/^$/p'

SMOKE_OK=0
if [[ $SMOKE -eq 1 ]]; then
  echo "== 6. smoke test"
  EXPECT=$(printf '%s\n' "${SPECS[@]}" | paste -sd, -)
  SMOKE_EXPECT="$EXPECT" "$ROOT/bin/smoke-test.sh" "$OUT" || SMOKE_OK=1
fi

echo
echo "== summary for $OUT"
echo "   diff:    $([[ $DIFF_OK -eq 0 ]] && echo OK || echo UNEXPECTED CHANGES)"
echo "   linkage: $([[ $LINK_OK -eq 0 ]] && echo PASS || echo FAIL - see above / $WORK/linkage.json)"
[[ $SMOKE -eq 1 ]] && echo "   smoke:   $([[ $SMOKE_OK -eq 0 ]] && echo PASS || echo FAIL)"
exit $(( DIFF_OK + LINK_OK + SMOKE_OK > 0 ))

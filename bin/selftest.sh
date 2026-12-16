#!/usr/bin/env bash
# Self-test of the re-shading recipe against the vendor jar: for every bundled library whose
# version is known, re-shade the SAME version through bin/replace-dep.sh and check that the result
# is byte-for-byte identical to the vendor jar (diff only, no smoke test).
#
# If a library reproduces exactly, the relocation rules generated for it are the vendor's rules,
# so an upgrade of that library changes nothing but the library itself. When the listing could only
# narrow a version down to a range (fingerprint), every candidate is tried: the IDENTICAL one is the
# version really bundled.
#
#   bin/selftest.sh                 # all libraries
#   bin/selftest.sh org.json:json   # just some (groupId:artifactId)
source "$(dirname "$0")/common.sh"

JAR="$(resolve_hz_jar)"
mkdir -p "$ROOT/build"
DEPS_JSON="$ROOT/build/deps-$(basename "$JAR" .jar).json"
"${HZJAR[@]}" list "$JAR" --json "$DEPS_JSON" > /dev/null

SPECS=()
while IFS= read -r line; do SPECS+=("$line"); done < <(python3 - "$DEPS_JSON" "$@" <<'PY'
import json, sys
rep = json.load(open(sys.argv[1]))
only = set(sys.argv[2:])
for d in rep["dependencies"]:
    ga = f"{d['g']}:{d['a']}"
    if d["g"].startswith("com.hazelcast") or (only and ga not in only):
        continue
    for loc in d["locations"]:
        if not loc["prefix"]:
            continue
        versions = [d["version"]]
        fp = loc.get("fingerprint")
        if loc.get("api_match", 1) < 0.98 or not d["version"]:
            versions = fp["versions"] if fp else []   # every candidate of the fingerprint
        for v in versions:
            print(f"{ga}:{v}@{loc['prefix'].replace('/', '.').rstrip('.')}")
PY
)

printf '%-75s %s\n' "library@location" "result"
FAILED=0
set +e +o pipefail
for spec in "${SPECS[@]}"; do
  label="selftest-$(echo "$spec" | tr ':@' '__')"
  out=$("$ROOT/bin/replace-dep.sh" --no-smoke --label "$label" "$spec" 2>&1)
  rc=$?
  counts=$(echo "$out" | sed -n '/== Jar diff/,/== 4/p' | grep -E '^ +(removed|added|changed): ' | awk '{print $2}' | paste -sd' ' -)
  read -r removed added changed <<< "$counts"
  if echo "$out" | grep -q 'BUILD FAILURE\|ERROR'; then
    res="BUILD FAILURE (see build/repack-$label/build.log)"; FAILED=$((FAILED + 1))
  elif [[ "$removed $added $changed" == "0 0 0" ]]; then
    res="IDENTICAL"
  elif [[ "$removed $changed" == "0 0" ]]; then
    res="IDENTICAL for every vendor entry, plus $added classes the vendor had filtered out"
  else
    res="differs: removed $removed, added $added, changed $changed$([[ $rc -ne 0 ]] && echo ' (see build/repack-'$label')')"
  fi
  printf '%-75s %s\n' "$spec" "$res"
done
rm -rf "$ROOT"/build/repack-selftest-* "$ROOT"/out/*selftest-*.jar
exit $(( FAILED > 0 ))

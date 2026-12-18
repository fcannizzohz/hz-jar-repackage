#!/usr/bin/env bash
# Self-test of the re-shading recipe against the vendor jar: for every bundled library, re-shade the
# SAME version through bin/replace-dep.sh and check that every vendor class comes out byte-for-byte
# identical (diff only, no smoke test).
#
# If a library reproduces exactly, the relocation rules generated for it are the vendor's rules,
# so an upgrade of that library changes nothing but the library itself. When the listing could only
# narrow a version down to a range (fingerprint), every candidate is tried: the IDENTICAL one is the
# version really bundled, and one match is enough.
#
#   bin/selftest.sh                 # all libraries
#   bin/selftest.sh org.json:json   # just some (groupId:artifactId)
#
# Exit code 0 only if every library was reproduced. Work folders of failed libraries are kept in build/.
source "$(dirname "$0")/common.sh"

JAR="$(resolve_hz_jar)"
mkdir -p "$ROOT/build"
DEPS_JSON="$ROOT/build/selftest-$$-deps.json"     # $$: concurrent runs must not share files
trap 'rm -f "$DEPS_JSON"' EXIT
"${HZJAR[@]}" list "$JAR" --json "$DEPS_JSON" > /dev/null

# One line per attempt: <library@location> <version>, or "-" when no version could be established
ATTEMPTS=$(python3 - "$DEPS_JSON" "$@" <<'PY'
import json, sys
rep = json.load(open(sys.argv[1]))
only = set(sys.argv[2:])
seen = set()
for d in rep["dependencies"]:
    ga = f"{d['g']}:{d['a']}"
    if d["g"].startswith("com.hazelcast") or (only and ga not in only):
        continue
    for loc in d["locations"]:
        if not loc["prefix"]:
            continue
        seen.add(ga)
        versions = [d["version"]]
        fp = loc.get("fingerprint")
        if loc.get("api_match", 1) < 0.98 or not d["version"]:
            versions = fp["versions"] if fp else []   # every candidate of the fingerprint
        for v in versions or ["-"]:
            print(f"{ga}@{loc['prefix'].replace('/', '.').rstrip('.')} {v}")
for ga in sorted(only - seen):
    sys.exit(f"{ga} is not a relocated library of this jar (see bin/list-deps.sh)")
PY
)
[[ -n "$ATTEMPTS" ]] || { echo "no relocated libraries found in $JAR" >&2; exit 2; }

# Reads diff.json, prints the verdict; exit code 0 if every vendor class was reproduced
verdict() {
  python3 - "$1" <<'PY'
import json, sys
d = json.load(open(sys.argv[1]))
meta = [n for n in d["changed"] if n.startswith("META-INF/maven/")]
changed = len(d["changed"]) - len(meta)
notices = [n for n in d["added"] if n.startswith("META-INF/repackaged-notices/")]
added = len(d["added"]) - len(notices)
if d["removed"] or changed:
    print(f"differs: removed {len(d['removed'])}, added {added}, changed {changed}")
    sys.exit(1)
extra = []
if added:
    extra.append(f"{added} entries the vendor had filtered out")
if notices:
    extra.append(f"{len(notices)} upstream notice file(s)")
print("IDENTICAL" + (" for every vendor entry, plus " + " and ".join(extra) if extra else "")
      + (f"; Maven metadata differs ({len(meta)} files)" if meta else ""))
PY
}

FAILED=0
GROUP=""
GROUP_OK=1
GROUP_WORK=()
close_group() {   # a library fails when none of its candidate versions reproduced it
  local w
  if [[ $GROUP_OK -eq 0 ]]; then
    echo "FAIL: $GROUP was not reproduced"
    FAILED=$((FAILED + 1))
    for w in ${GROUP_WORK[@]+"${GROUP_WORK[@]}"}; do echo "      see $w.log"; done
  else
    for w in ${GROUP_WORK[@]+"${GROUP_WORK[@]}"}; do rm -rf "$w" "$w.log" "$w.plan.log"; done
  fi
  GROUP_WORK=()
}

printf '%-75s %s\n' "library@location" "result"
while read -r lib version; do
  if [[ "$lib" != "$GROUP" ]]; then
    close_group
    GROUP="$lib"; GROUP_OK=0
  fi
  if [[ "$version" == "-" ]]; then
    printf '%-75s %s\n' "$lib" "version unknown (no fingerprint)"
    continue
  fi
  spec="${lib%@*}:$version@${lib##*@}"
  label="selftest-$$-$(echo "$spec" | tr ':@' '__')"
  work="$ROOT/build/repack-$label"
  GROUP_WORK+=("$work")
  rc=0
  "$ROOT/bin/replace-dep.sh" --no-smoke --label "$label" "$spec" > "$work.log" 2>&1 < /dev/null || rc=$?
  if [[ ! -f "$work/diff.json" ]]; then
    res="NOT BUILT"
  elif res=$(verdict "$work/diff.json"); then
    if [[ $rc -eq 0 ]]; then GROUP_OK=1; else res="$res, but a check failed"; fi
  fi
  printf '%-75s %s\n' "$spec" "$res"
  rm -f "$ROOT"/out/*-"$label".jar
done <<< "$ATTEMPTS"
close_group
echo
if [[ $FAILED -gt 0 ]]; then echo "SELF-TEST FAILED: $FAILED libraries"; exit 1; fi
echo "SELF-TEST PASSED"

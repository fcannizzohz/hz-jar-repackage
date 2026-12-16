#!/usr/bin/env bash
# Start a Hazelcast Enterprise member and a client from the given jar and exercise the bundled
# libraries (YAML/JSON config, JSON queries, jackson-jr, a Jet job). Exit code 0 = pass.
#
#   bin/smoke-test.sh out/hazelcast-enterprise-5.6.0-json-20261213.jar
#   bin/smoke-test.sh                       # the vendor jar, as a baseline
#
# Needs HZ_LICENSEKEY. JVM: $SMOKE_JAVA_HOME, else JDK 21, else 17, else java on PATH.
# SMOKE_EXPECT=g:a:v,... also asserts the versions recorded in the jar's pom.properties.
# Report: console table, plus build/smoke-report-<jar>.md and .json (override with SMOKE_REPORT).
source "$(dirname "$0")/common.sh"

if [[ $# -ge 1 ]]; then JAR="$1"; else JAR="$(resolve_hz_jar)"; fi
JAVA="$(smoke_java)"
if [[ -z "${HZ_LICENSEKEY:-}" ]]; then
  echo "HZ_LICENSEKEY is not set: export an Enterprise license key and re-run." >&2
  exit 2
fi
# jackson-annotations on the classpath, as a user application would have it: lets the smoke test
# check that Jet's JsonUtil honours @JsonProperty (jackson-jr-annotation-support)
fetch() { python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import hzjar; print(hzjar.fetch(*sys.argv[2:5], quiet=True))' "$ROOT/tools" "$@"; }
ANNOTATIONS=$(fetch com.fasterxml.jackson.core jackson-annotations "${SMOKE_JACKSON_ANNOTATIONS:-2.18.1}")
# slf4j-api, as almost every application has it: the bundled HikariCP and jvector log through an
# unrelocated org.slf4j, so JDBC data connections and vector collections need it on the classpath
SLF4J=$(fetch org.slf4j slf4j-api 2.0.16)
# Versions as verified against the classes by the dependency listing (covers libraries without
# metadata and the license-shaded Jackson copy), handed to the smoke test as a properties file
VERSIONS="$ROOT/build/versions-$(basename "$JAR" .jar).properties"
mkdir -p "$ROOT/build"
python3 - "$ROOT/tools" "$JAR" "$VERSIONS" <<'PY' || echo "(dependency listing failed: versions from jar metadata only)" >&2
import sys, io, contextlib
sys.path.insert(0, sys.argv[1])
import hzjar
with contextlib.redirect_stderr(io.StringIO()):
    rep = hzjar.analyse(sys.argv[2])
lines = []
for d in rep["dependencies"]:
    for loc in d["locations"]:
        key = f"{d['g']}:{d['a']}"
        if loc["prefix"] == "com/hazelcast/license/shaded/":
            key = "license: " + key
        elif loc["prefix"] != "com/hazelcast/shaded/":
            continue
        fp = loc.get("fingerprint")
        if d["version"] and loc.get("api_match", 0) >= 0.98:
            v = d["version"] + " (verified)"
        elif fp:
            vs = fp["versions"]
            v = (vs[0] if len(vs) == 1 else f"{vs[0]}..{vs[-1]}") + " (fingerprint)"
        else:
            v = (d["version"] or "?") + " (unverified)"
        lines.append(key.replace(":", "\\:").replace(" ", "\\ ") + "=" + v)   # java.util.Properties escaping
open(sys.argv[3], "w").write("\n".join(lines) + "\n")
PY
REPORT="${SMOKE_REPORT:-$ROOT/build/smoke-report-$(basename "$JAR" .jar).md}"
echo "Smoke test of $JAR with $JAVA"
# The flags Hazelcast recommends on JDK 17+ (see the Hazelcast docs, "Running in modular Java").
exec "$JAVA" \
  --add-modules java.se \
  --add-exports java.base/jdk.internal.ref=ALL-UNNAMED \
  --add-opens java.base/java.lang=ALL-UNNAMED \
  --add-opens java.base/sun.nio.ch=ALL-UNNAMED \
  --add-opens java.management/sun.management=ALL-UNNAMED \
  --add-opens jdk.management/com.sun.management.internal=ALL-UNNAMED \
  -Dhazelcast.logging.type=jdk \
  -Djava.util.logging.config.file="$ROOT/smoke/logging.properties" \
  -Dsmoke.report="$REPORT" \
  -Dsmoke.versions="$VERSIONS" \
  -cp "$JAR:$ANNOTATIONS:$SLF4J" "$ROOT/smoke/SmokeTest.java"

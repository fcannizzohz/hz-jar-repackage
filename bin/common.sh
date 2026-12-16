# shellcheck shell=bash
# Shared helpers for the hz-jar-repackage scripts.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
HZJAR=(python3 "$ROOT/tools/hzjar.py")
HZ_VERSION="${HZ_VERSION:-5.6.0}"

# Resolve the vendor jar: $HZ_JAR if set, otherwise com.hazelcast:hazelcast-enterprise:$HZ_VERSION
# from the local Maven repository, fetching it with Maven (your settings.xml, i.e. the Hazelcast
# repository) when it is not there yet.
resolve_hz_jar() {
  if [[ -n "${HZ_JAR:-}" ]]; then
    [[ -f "$HZ_JAR" ]] || { echo "HZ_JAR=$HZ_JAR does not exist" >&2; exit 2; }
    echo "$HZ_JAR"; return
  fi
  local m2="${M2_REPO:-$HOME/.m2/repository}"
  local jar="$m2/com/hazelcast/hazelcast-enterprise/$HZ_VERSION/hazelcast-enterprise-$HZ_VERSION.jar"
  if [[ ! -f "$jar" ]]; then
    echo "Fetching com.hazelcast:hazelcast-enterprise:$HZ_VERSION with Maven ..." >&2
    mvn -q dependency:get -Dartifact="com.hazelcast:hazelcast-enterprise:$HZ_VERSION" -Dtransitive=false >&2
  fi
  echo "$jar"
}

# A JDK for running Hazelcast. SMOKE_JAVA_HOME wins; otherwise a HotSpot JDK 21, then 17 (macOS
# java_home listing, OpenJ9 builds such as IBM Semeru are skipped), then java on PATH.
smoke_java() {
  if [[ -n "${SMOKE_JAVA_HOME:-}" ]]; then echo "$SMOKE_JAVA_HOME/bin/java"; return; fi
  if [[ -x /usr/libexec/java_home ]]; then
    local v line
    for v in 21 17; do
      line=$(/usr/libexec/java_home -V 2>&1 | grep -E "^\s+$v[.0-9]* " | grep -viE 'semeru|openj9|ibm' | head -1 || true)
      if [[ -n "$line" ]]; then echo "${line##* }/bin/java"; return; fi
    done
  fi
  command -v java
}

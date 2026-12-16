#!/usr/bin/env bash
# List the third-party libraries bundled inside the Hazelcast Enterprise shaded jar.
#
#   bin/list-deps.sh                     # jar of $HZ_VERSION (default 5.6.0) from ~/.m2
#   bin/list-deps.sh path/to/hazelcast-enterprise-x.y.z.jar
#   HZ_VERSION=5.5.7 bin/list-deps.sh
#
# For every library: Maven coordinates, version, where the version came from (pom.properties,
# THIRD-PARTY.txt or an API fingerprint), the relocated package it lives under and whether the
# classes really match that version. A JSON copy is written to build/deps-<name>.json.
source "$(dirname "$0")/common.sh"

if [[ $# -ge 1 ]]; then JAR="$1"; else JAR="$(resolve_hz_jar)"; fi
mkdir -p "$ROOT/build"
"${HZJAR[@]}" list "$JAR" --json "$ROOT/build/deps-$(basename "$JAR" .jar).json"

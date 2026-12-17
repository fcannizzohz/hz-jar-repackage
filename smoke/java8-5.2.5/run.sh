#!/usr/bin/env bash
set -euo pipefail

source_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo_dir="$(cd "$source_dir/../.." && pwd)"
work_dir="$repo_dir/build/verify-5.2.5-java8"
patched="${1:?path to the patched Enterprise JAR}"
jdk8="${2:?path to JDK 8}"
member_jar="${3:?path to the member JAR}"
member_class="${4:-Member}"

"$jdk8/bin/java" -version
mkdir -p "$work_dir/classes8/client" "$work_dir/classes8/member"
"$jdk8/bin/javac" -cp "$member_jar" -d "$work_dir/classes8/member" "$source_dir/$member_class.java"
"$jdk8/bin/javac" -cp "$patched" -d "$work_dir/classes8/client" "$source_dir/Client.java"
"$jdk8/bin/java" -XX:ActiveProcessorCount=4 -cp "$member_jar:$work_dir/classes8/member" "$member_class" > "$work_dir/member.log" 2>&1 &
member_pid=$!
trap 'kill "$member_pid" 2>/dev/null || true' EXIT
for ((attempt = 0; attempt < 20; attempt++)); do
    if grep -q '^MEMBER_READY$' "$work_dir/member.log"; then
        "$jdk8/bin/java" -XX:ActiveProcessorCount=4 -cp "$patched:$work_dir/classes8/client" Client
        exit 0
    fi
    if ! kill -0 "$member_pid" 2>/dev/null; then
        break
    fi
    sleep 1
done
cat "$work_dir/member.log"
exit 1

# Hazelcast Enterprise 5.2.5 JSON dependency patch

The patched Enterprise JAR passed the byte-diff and linkage checks and a Java 8 client smoke test against a Hazelcast Community 5.2.5 member. An Enterprise member started from the patched JAR on Java 8 rejected the available license key, so the Enterprise member runtime remains unverified.

## Artifact

| Item | Value |
| --- | --- |
| Vendor input | `com.hazelcast:hazelcast-enterprise:5.2.5` |
| Vendor input SHA-256 | `bd149d2b6fcde7995b207c9d04ec4a5b0e6be838a79737c5aa65fd34872c037b` |
| Patched output | [hazelcast-enterprise-5.2.5-json-jackson-security.jar](out/hazelcast-enterprise-5.2.5-json-jackson-security.jar) |
| Patched output SHA-256 | `ea42764c12fde0656ae0d8aef5cf1702822c21ccbc030f434a3b8f19fb249b0a` |

| Dependency | Vendor version | Patched version | Reason |
| --- | --- | --- | --- |
| `org.json:json` | `20231013` | `20260719` | Limits numeric conversion length. [CVE-2026-59171](https://github.com/advisories/GHSA-ghc9-756g-vrcv) |
| `com.fasterxml.jackson.core:jackson-core` | `2.15.2` | `2.18.12` | The vendor version falls in the affected range. The selected release stays on the 2.18 line and includes the follow-up to the original async parser fix. [CVE-2026-18401](https://github.com/advisories/GHSA-72hv-8253-57qq), [follow-up advisory](https://github.com/advisories/GHSA-642r-3gj9-2pj5) |
| `tools.jackson.core:jackson-core` | Absent | Not applicable | Inspection of the vendor JAR found no Jackson 3.x classes or Maven metadata. |

## How the patch was built

1. Read the embedded Maven metadata and matched the upstream class files to the vendor archive. Hazelcast 5.2.5 relocates the libraries to `com.hazelcast.org.json` and `com.hazelcast.com.fasterxml.jackson.core`. The repackaging tool was updated to detect that older layout.
2. Ran Maven Shade on the two replacement dependencies using the vendor relocation rules. The input is a non-multi-release JAR, so the replacement uses the base classes and omits the upstream multi-release variants. Both replacement libraries have Java 8 class-file versions.
3. Removed the identified old library entries and their Maven metadata and merged in the relocated replacements. The vendor manifest and Hazelcast's own class files matched the originals byte for byte. Distinct upstream Jackson notices that shared filenames with vendor notices were added under `META-INF/repackaged-notices/`.

From the repository root, rebuild using the versions above.

```bash
HZ_VERSION=5.2.5 MAVEN_CENTRAL_URL=https://repo.maven.apache.org/maven2 \
  bin/replace-dep.sh --label json-jackson-security --no-smoke \
  org.json:json:20260719 \
  com.fasterxml.jackson.core:jackson-core:2.18.12
```

This command runs the build, byte diff, linkage check, and dependency listing. The Java 8 harness below runs separately. [Build log](build/repack-json-jackson-security/build.log), [repackaging plan](build/repack-json-jackson-security/plan.json), [dependency listing](build/repack-json-jackson-security/deps-after.json)

The linked JAR and evidence files under `out/` and `build/` are local build outputs. A fresh checkout can recreate them using the commands in this report.

## Static verification

| Check | Result |
| --- | --- |
| Archive integrity | Passed ZIP integrity and duplicate-entry checks. |
| Byte diff | Passed. 11,302 file entries matched byte for byte. Differences were confined to the two library trees and their metadata and notices. |
| Dependency versions | Verified 31 of 31 `org.json` classes and 211 of 211 Jackson Core base classes against their upstream versions. |
| Binary linkage | Passed with zero new findings against the vendor JAR. The checker used JDK 21 class definitions. Java 8 runtime behavior was tested separately. [Linkage results](build/repack-json-jackson-security/linkage.json) |

## Java 8 smoke test

Both JVMs ran **Azul Zulu OpenJDK 8u512**, build `1.8.0_512-b08`, on macOS arm64. JDK 8 compiled the smoke sources. The member used the vendor Community 5.2.5 JAR. The separate client JVM used the patched Enterprise JAR as its only Hazelcast dependency. [Java 8 test log](build/verify-5.2.5-java8/java8-smoke.log), [Community member log](build/verify-5.2.5-java8/member.log)

| Test | Result |
| --- | --- |
| Loaded library versions | Passed. Jackson's `JsonFactory` reported `2.18.12`. The loaded archive's Maven metadata reported `org.json` `20260719`. |
| `org.json` parsing | Passed. Parsed a JSON object and read its integer field. |
| Everit JSON Schema | Passed. Validated the parsed object against a schema with a required field. |
| Hazelcast Jet JSON | Passed. Serialized a Java map and read its value back through `JsonUtil`. |
| Jackson non-blocking parser | Passed. Parsed an array and checked the integer and decimal values, token sequence, and end of input. |
| Client YAML and `IMap` | Passed. Loaded the client YAML, connected to the member over loopback, and completed a put/get round trip. |
| Enterprise member startup | Blocked. Starting the patched Enterprise member on the same Java 8 runtime returned `InvalidLicenseException: Invalid License Key!`. |

To rerun the Community-backed smoke test, set `JDK8_HOME` to the JDK 8 home and `COMMUNITY_JAR` to the vendor Community 5.2.5 JAR. The harness starts the member on loopback port 15726 and stops it when the test ends. [Harness](smoke/java8-5.2.5/run.sh), [client source](smoke/java8-5.2.5/Client.java), [member source](smoke/java8-5.2.5/Member.java)

```bash
mkdir -p build/verify-5.2.5-java8
bash smoke/java8-5.2.5/run.sh \
  out/hazelcast-enterprise-5.2.5-json-jackson-security.jar \
  "$JDK8_HOME" "$COMMUNITY_JAR" \
  > build/verify-5.2.5-java8/java8-smoke.log 2>&1
```

To repeat the Enterprise startup check, set `HZ_LICENSEKEY` and pass the patched JAR as the third argument and `EnterpriseMember` as the fourth. [Enterprise member source](smoke/java8-5.2.5/EnterpriseMember.java)

## Verification limits

The smoke tests exercised ordinary parser behavior. The CVE remediation is based on the verified upstream replacement versions. Enterprise-only behavior still needs a test with a license accepted by 5.2.5.

The embedded Maven metadata identifies the replacements. The vendor's original attribution reports still list the original dependency versions, so a scanner that reads those reports may show stale versions. The output is a custom repackaging of the vendor JAR.

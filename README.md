# Repackaging the Hazelcast Enterprise shaded jar

> **Disclaimer.** This is a technical feasibility spike only. Repackaging the Hazelcast Enterprise jar
> is not a practice endorsed by Hazelcast. A jar produced with these tools is not a Hazelcast artifact,
> and Hazelcast does not support it. Do not run it in production. The supported way to get an upgraded
> third-party library is an official Hazelcast release or patch.

`com.hazelcast:hazelcast-enterprise` ships as one shaded jar. It holds Hazelcast's modules plus about
20 third-party libraries, copied in and relocated under `com.hazelcast.shaded`. Up to 5.7.0 the
license extractor has its own Jackson copy under `com.hazelcast.license.shaded`. When a scanner flags
one of these libraries, the usual Maven fix of overriding the dependency version does nothing, because
the library is no longer a dependency. Its classes are inside the vendor jar.

The tools here:

1. list what is bundled, with the versions the classes really are;
2. replace bundled libraries with newer versions, relocated exactly as the vendor did, so the result
   is a drop-in jar;
3. check the result with a byte diff, a static linkage check, and a smoke test per bundled library.

Nothing is published or installed. The build runs `mvn package` in `build/`, and Maven downloads the
libraries (and the vendor jar, if missing) into `~/.m2` as it always does.

## Risks of shipping custom dependencies

Read this before using a repackaged jar anywhere. A point marked [verified] was demonstrated in this
spike, with the evidence named. [not tested] marks a known gap.

Each point also says whether it would still apply if Hazelcast shipped an *unshaded jar*: the same
jar with the libraries as ordinary Maven dependencies, which a customer upgrades by overriding versions
in their own build. An unshaded jar would remove the packaging risks (modified binary, metadata,
signatures, missing dependencies). It would keep the risk of running a library version Hazelcast never
tested, and it would add classpath conflicts with the application.

### Support and ownership

- **No vendor support.** Hazelcast did not build or test a repackaged jar and does not support it.
  Whoever deploys it owns it, including the rebuild for every later Hazelcast release.
  *Unshaded jar:* smaller but still present. Hazelcast's jar would be unchanged, but Hazelcast would
  never have tested it with the overridden library version. This spike did not check Hazelcast's
  support policy for that case.
- **It is not the published artifact.** [verified] The jar's bytes differ from the vendor jar
  (`bin/replace-dep.sh` lists every changed entry). Checksum pinning, SBOMs, provenance attestations
  and repository policies that verify vendor artifacts will flag or reject it.
  *Unshaded jar:* no. Hazelcast's jar keeps its published checksum, and the new library is the
  upstream's own artifact.
- **Licence terms.** Check the Enterprise agreement before modifying the binary or distributing the
  modified copy, even internally. The replaced libraries' licences apply. This is not legal advice.
  *Unshaded jar:* mostly no. The Hazelcast binary is not modified. The libraries' licences still apply.

### Runtime compatibility

- **A missing class or method breaks at first use.** [verified] Downgrading classgraph to 4.8.20
  removed 3 methods that `IntegrityChecker` and Jet call, and the member failed at start with
  `NoSuchMethodError`. The JVM loads classes lazily, so a break in a library behind an optional
  feature (HikariCP for JDBC data connections, jvector for vector collections) appears only when that
  feature is first used. The linkage check (`hzjar.py linkage`) finds these before anything runs.
  *Unshaded jar:* the same. Maven accepts a version override without checking what Hazelcast calls, so
  a linkage check is needed either way.
- **The application must supply some libraries.** [verified] Hazelcast leaves some packages
  unrelocated:
  - `com.fasterxml.jackson.annotation`. After upgrading the bundled jackson-jr from 2.19.2 to 2.23.1,
    Jet's `JsonUtil` fails with `NoSuchMethodError` on `JsonAutoDetect$Value.construct` when the
    application has jackson-annotations 2.18.1. The vendor jar works with 2.18.1.
  - `org.slf4j`. The bundled HikariCP and jvector log through it. Without slf4j-api, even the vendor
    5.6.0 jar fails with `NoClassDefFoundError: org/slf4j/LoggerFactory` on a vector collection or a
    JDBC pool.

  So an upgrade inside the jar can force an upgrade in the application. The linkage check only looks
  at classes inside the jar and cannot see this; the smoke tests and the customer's own tests can.
  *Unshaded jar:* yes, and wider. Every library would share one version with the application, so a
  conflict could hit any of the 20, not just these two. Relocation exists to prevent that.
- **Behaviour changes pass every static check.** [verified] A changed default, parsing rule or output
  format keeps every signature intact, as does code reached by reflection or by class names in
  strings. One example, in the vendor 5.7.2 jar itself: `JsonUtil.toJson` rejects the map that
  `JsonUtil.mapFrom` returns (a jackson-jr 3 `DeferredMap`), and nothing static would flag it.
  *Unshaded jar:* the same.
- **Major version jumps.** [not tested] snakeyaml-engine 2.10 to 3.2 passed the diff, the linkage
  check and the smoke test, but its release notes were not reviewed. Treat a major upgrade as a code
  change that needs the customer's full regression suite.
  *Unshaded jar:* the same.
- **New transitive dependencies are not bundled.** [verified] `plan` warns when the new version
  declares a dependency the jar lacks, but does not add it. The vendor jar already has such gaps: 5.6.0
  bundles commons-statistics without commons-rng and commons-numbers-fraction without
  commons-numbers-core. The methods Hazelcast calls work, but `Fraction` cannot be loaded, and
  reflecting over the distribution classes fails with `NoClassDefFoundError`.
  *Unshaded jar:* no. Maven resolves the new dependencies, though they can conflict with others.
- **Each JDK runs different classes.** [verified] The jar is multi-release. Hazelcast's classes target
  Java 17, jackson-core has variants for Java 11, 17 and 21, and jvector's vector code has variants
  under `META-INF/versions/20` and `22`. This spike ran on Temurin 21 only, so the Java 17 and 22+
  variants were [not tested]. A new library must also target Java 17 or lower, which the tools do not
  check. The libraries upgraded here are Java 8 bytecode.
  *Unshaded jar:* the same. These variants belong to the libraries.
- **Jackson is bundled twice.** [verified] In 5.5, 5.6 and 5.7.0 there is a copy under
  `com.hazelcast.shaded` and another under `com.hazelcast.license.shaded`, which `LicenseExtractorV7`
  uses to decode the license key. Upgrading one copy leaves the other old. A broken license copy would
  stop members from starting.
  *Unshaded jar:* no. There would be one copy, shared by all of Hazelcast.
- **Partly bundled libraries become whole.** [verified] The vendor bundles 154 of jctools' 356
  classes. A replacement bundles all of the new version; the jar grows, and no test touches the extra
  classes.
  *Unshaded jar:* not applicable. A Maven dependency always brings the whole library.
- **Service registrations.** [verified] A new version's `META-INF/services` files are bundled only if
  the vendor jar had them. That keeps woodstox from becoming the JVM-wide StAX provider (the smoke test
  checks this), but a new feature that relies on a new registration would not be wired up.
  *Unshaded jar:* the opposite risk. `woodstox-core-7.3.0.jar` registers itself for
  `javax.xml.stream.XMLInputFactory`, `XMLOutputFactory` and `XMLEventFactory` [verified], so on the
  classpath it would replace the JDK's StAX implementation for the whole application.

### Cluster, clients and data

- **The client is in the same jar.** [verified] Client applications that use the repackaged jar get
  the replaced libraries too.
  *Unshaded jar:* the same.
- **Not tested:** clusters that mix repackaged and vendor members, rolling upgrades, persistence and
  hot restart, WAN replication, the CP subsystem, SQL, Management Center, load and performance. The
  smoke test covers start-up and the main path through each bundled library.
  *Unshaded jar:* the same. These gaps come from the library change, not the packaging.

### Metadata and packaging

- **Scanners can report wrong versions.** [verified] A jar holds one `pom.properties` per artifact.
  When a library is bundled twice and one copy is replaced, the metadata describes the replaced copy.
  The vendor 5.6.0 jar already says the license jackson-core is 2.19.2 while its classes are 2.18.1.
  The tools do not update `THIRD-PARTY.txt` or `attribution.txt`, which become stale.
  *Unshaded jar:* no. Scanners would read the real coordinates from the build. This is the main thing
  an unshaded jar fixes.
- **OSGi manifest.** [verified; OSGi itself not tested] The vendor manifest is kept as is, and its
  `Export-Package` and `Import-Package` headers describe the original contents. The jackson-core 2.23.1
  upgrade adds 3 packages (`...fdp.v2_23_1`) and removes 1 (`...fdp.v2_19_2`) that the manifest does
  not reflect.
  *Unshaded jar:* a different risk. The manifest's `Import-Package` version ranges might not accept
  the newer library. Not tested.
- **Signatures.** [verified] The 5.6.0 and 5.7.2 jars are not signed. If a later one is, repackaging
  breaks the signature, and the tools drop the signature files.
  *Unshaded jar:* no. Hazelcast's jar stays intact.

### Supply chain and process

- **Downloads are not verified.** [verified] `hzjar.py fetch` checks neither checksums nor
  signatures. Maven 3 (3.9.16 here) only warns on a checksum mismatch unless run with `-C`, and never
  checks PGP signatures. Build from a vetted internal repository.
  *Unshaded jar:* the same.
- **Every Hazelcast release needs the work redone.** [verified] What is bundled changes between
  versions: 5.5 has no agrona or commons; 5.7.0 moved JSON support to Jackson 3 and also bundles
  Jackson 2 databind; 5.7.2 dropped the license Jackson copy. A recipe for one version does not carry
  over. A Hazelcast release that fixes the same CVE supersedes the custom jar.
  *Unshaded jar:* partly. Nothing needs rebuilding, but each override must be re-checked at every
  upgrade: a version pinned in `dependencyManagement` keeps winning, so it can silently downgrade a
  library that a later Hazelcast release already upgraded.
- **Scope tested.** Temurin 21 on macOS, vendor jars 5.5.0 to 5.7.2, five replacements on 5.6.0 and
  one on 5.7.2.

### If it is used anyway

1. Run `bin/selftest.sh` on the exact Hazelcast version, to show the recipe reproduces the vendor jar.
2. Replace as few libraries as possible, with the smallest version jump that fixes the issue.
3. Require diff OK, linkage PASS and smoke PASS. Then run the customer's regression, performance and
   failover tests on every JDK and every jackson-annotations version the applications use.
4. Don't mix repackaged and vendor members in one cluster unless that has been tested.
5. Record what was replaced and why, and move back to an official release once one ships the fix.

## Requirements

- Maven 3.9+, Python 3 (standard library only), and a JDK 17 or 21 for the smoke test. On macOS a
  HotSpot JDK is picked automatically; set `SMOKE_JAVA_HOME` to choose one.
- A JDK with a `jmods` directory for the linkage check, which stops with an error without one. Some
  JDK 24+ builds have none. It looks at `LINKAGE_JAVA_HOME`, `JAVA_HOME`, the macOS JDKs, then the `java`
  on the PATH.
- Access to Maven Central, and to the Hazelcast repository through your `settings.xml` if the vendor
  jar is not in `~/.m2` yet.
- `HZ_LICENSEKEY` set to an Enterprise license for the smoke test. It is passed to the member config in
  memory only.

## Quick start

Run everything from this folder, with `export HZ_LICENSEKEY=...` done once.

```bash
bin/list-deps.sh                              # what 5.6.0 bundles
bin/replace-dep.sh org.json:json:20261213     # build, diff, linkage check, smoke test
```

`replace-dep.sh` takes `groupId:artifactId:newVersion`, writes
`out/hazelcast-enterprise-<version>-<label>.jar` (the default label is `artifactId-newVersion`, plus
the `@prefix` if one is given), exits non-zero if any check fails, and ends with:

```
== summary for out/hazelcast-enterprise-5.6.0-json-20261213.jar
   diff:    OK
   linkage: PASS
   smoke:   PASS
```

More ways to call it:

```bash
# a library bundled twice: pick the copy with @prefix (without it, every copy is replaced)
bin/replace-dep.sh com.fasterxml.jackson.core:jackson-core:2.23.1@com.hazelcast.shaded

# libraries that belong together go in one call; --label names the output jar
bin/replace-dep.sh --label jackson-2.23.1 \
  com.fasterxml.jackson.core:jackson-core:2.23.1@com.hazelcast.shaded \
  com.fasterxml.jackson.jr:jackson-jr-objects:2.23.1 \
  com.fasterxml.jackson.jr:jackson-jr-annotation-support:2.23.1

# build and check without the smoke test (no license needed)
bin/replace-dep.sh --no-smoke org.snakeyaml:snakeyaml-engine:3.2
```

Run the smoke test on its own:

```bash
bin/smoke-test.sh                                                   # the vendor jar, as a baseline
bin/smoke-test.sh out/hazelcast-enterprise-5.6.0-json-20261213.jar  # a repackaged jar

# also assert versions (g:a:v, comma separated, @prefix for one copy)
SMOKE_EXPECT=org.json:json:20261213 bin/smoke-test.sh out/hazelcast-enterprise-5.6.0-json-20261213.jar

# with the jackson-annotations version the application really uses
SMOKE_JACKSON_ANNOTATIONS=2.18.1 bin/smoke-test.sh out/hazelcast-enterprise-5.6.0-jackson-2.23.1.jar
```

The other checks also run on their own:

```bash
V=~/.m2/repository/com/hazelcast/hazelcast-enterprise/5.6.0/hazelcast-enterprise-5.6.0.jar
python3 tools/hzjar.py linkage out/hazelcast-enterprise-5.6.0-json-20261213.jar \
  --target com/hazelcast/shaded/org/json/ --baseline $V
python3 tools/hzjar.py diff $V out/hazelcast-enterprise-5.6.0-json-20261213.jar
bin/selftest.sh                  # re-shade every library at its current version (several minutes)
bin/selftest.sh org.json:json    # one library
```

### Other Hazelcast versions

Every command reads the version from `HZ_VERSION` (default 5.6.0) or the jar from `HZ_JAR`:

```bash
HZ_VERSION=5.7.2 bin/list-deps.sh
HZ_VERSION=5.7.2 bin/replace-dep.sh org.json:json:20261213
HZ_VERSION=5.7.2 bin/smoke-test.sh
HZ_JAR=/path/to/hazelcast-enterprise-5.6.1.jar bin/replace-dep.sh org.json:json:20261213
```

The jar comes from `~/.m2`, or Maven downloads it. Bundled libraries change between releases, so list
before choosing what to replace, and run `bin/selftest.sh` once per new version. Output names carry
the version, so jars for different versions don't overwrite each other.

## How listing works: `bin/list-deps.sh`

Versions come from three places, in order:

- `META-INF/maven/<g>/<a>/pom.properties`, left in the jar by the shade plugin;
- `THIRD-PARTY.txt` (Hazelcast's licence report) where the metadata was stripped;
- the classes. Each original library jar is fetched, and its classes are found in the vendor jar under
  every `.../shaded/` prefix. Their API (hierarchy, field and method descriptors, without the
  relocation prefix) is compared with the declared version. On a mismatch, or with no declared
  version, nearby versions are tried and the best match is reported.

Output for 5.6.0, abridged:

```
artifact                                     version  version from    relocated under               classes  check
com.fasterxml.jackson.core:jackson-core      2.19.2   pom.properties  com.hazelcast.license.shaded  176/211  API differs (94%) looks like 2.18.1 (100%)
com.fasterxml.jackson.core:jackson-core      2.19.2   pom.properties  com.hazelcast.shaded          211/211  verified
com.fasterxml.jackson.core:jackson-databind  2.18.1   pom.properties  com.hazelcast.license.shaded  789/789  verified
org.jctools:jctools-core                     ?        unknown         com.hazelcast.shaded          154/356  looks like 4.0.2..4.0.7 (100%)
org.objenesis:objenesis                      ?        unknown         com.hazelcast.shaded          43/44    looks like 3.2..3.4 (100%)
...
```

What it shows for 5.6.0:

- The license jackson-core is 2.18.1, although the only jackson-core metadata in the jar says 2.19.2.
  `bin/selftest.sh` confirms it: re-shading 2.18.1 at that prefix reproduces the vendor classes.
  A replacement removes the entries of the version really found, not only those of the declared one.
- jctools and objenesis have no metadata. The fingerprint gives a range, and `bin/selftest.sh` pins
  them: jctools 4.0.5 and objenesis 3.4 reproduce the vendor classes byte for byte.
- isorelax and xsdlib metadata comes from woodstox-core, which embeds them under its own
  `com.ctc.wstx.shaded`; they are replaced along with woodstox.
- `THIRD-PARTY.txt` lists commons-math3, commons-rng and other commons modules that are not in the jar.

The analysis is also written to `build/deps-<jar>.json`.

## How replacement works: `bin/replace-dep.sh`

`tools/hzjar.py plan` writes a small, plain Maven reactor to `build/repack-<label>/`:

```
relocated-N   maven-shade-plugin over the new library jar(s) only, with the vendor's relocations
repackaged    maven-shade-plugin over [vendor jar minus every entry of the old version] + relocated-N,
              with no relocation, so Hazelcast's own classes are copied byte for byte
```

Two stages keep Hazelcast's bytecode out of the relocator; only the new library is rewritten.

The vendor's relocation is reconstructed from the jar (`vendor_relocation_rules`):

- Patterns are the relocated package roots cut at three segments (`com.ctc.wstx`,
  `com.fasterxml.jackson`, `org.json`). The cut matters because shade also rewrites string constants
  that start with a pattern, such as woodstox property names and Jackson's `PackageVersion` group id.
- Packages that the vendor's relocated classes still reference unrelocated become excludes, for
  example `com.fasterxml.jackson.annotation`, which `JsonUtil` uses when the application has it.
- Multi-release entries (`META-INF/versions/N/...`) are relocated with `rawString` patterns, because
  maven-shade-plugin does not relocate them (MSHADE-406). Hazelcast's own `hazelcast-parent/pom.xml`
  uses the same workaround.
- The new library's `META-INF/services` files are bundled only where the vendor jar had them. The
  vendor jar has none of woodstox's `javax.xml.stream.*` providers, and an upgraded woodstox keeps it
  that way.
- The vendor manifest (OSGi headers, `Multi-Release`, `Main-Class`, `Automatic-Module-Name`) is kept
  byte for byte, and `LICENSE`, `NOTICE` and `DEPENDENCIES` are filtered as the vendor build does.

After the build the script runs four checks:

| check   | what it proves |
|---------|----------------|
| diff    | every entry outside the replaced library and its metadata is byte-identical to the vendor jar |
| linkage | every class, method and field that Hazelcast and the other bundled libraries use in the new library exists, and so does everything the new library uses in the rest of the jar; no concrete class misses an abstract method across that boundary. Members inherited from JDK types are checked against the JDK's jmods. Only findings the vendor jar does not already have count |
| list    | the new jar's listing shows the new version, verified |
| smoke   | `bin/smoke-test.sh` with the replaced libraries' expected versions |

`bin/selftest.sh` re-shades every bundled library at its current version through `replace-dep.sh`.
On 5.6.0 every copy reproduces the vendor classes byte for byte. jctools additionally gains the
packages the vendor build filtered out, the license jackson-core's `pom.properties` changes to say
2.18.1, and libraries whose LICENSE or NOTICE differs from the vendor's file of the same name add theirs
under `META-INF/repackaged-notices/`. It exits non-zero if any library is not reproduced, and keeps that
library's work folder and log in `build/`. This shows the generated rules are the vendor's, so an upgrade changes the library and nothing
else.

## The smoke test: `bin/smoke-test.sh [jar]`

`smoke/SmokeTest.java` runs as a single-file source launch with the jar under test on the classpath,
plus `jackson-annotations` and `slf4j-api` as an application would have them. With no argument it
tests the vendor jar.

Each bundled library gets two kinds of test. Hazelcast tests go through the Hazelcast code that uses
the library, found from the jar's bytecode references (`YamlConfigSchemaValidator` uses everit and
org.json, `ReflectiveCompactSerializer` uses objenesis, `PartitionLimitEstimatingSearcher` uses
commons-statistics). Direct tests call the relocated library API through reflection, so a missing API
fails one test instead of the run.

| library | Hazelcast tests | direct tests |
|---|---|---|
| snakeyaml-engine | YAML member and client config, anchors and aliases | load and dump |
| org.json, everit-json-schema | invalid YAML config rejected by schema validation | parse JSON; validate documents against a schema |
| jackson-core (2 and 3) | `HazelcastJsonValue` queries on nested attributes and arrays, sorted index | streaming parser and generator |
| jackson-databind (2 and 3, 5.7+) | | mapper round trip |
| jackson-jr (2, or 3 in 5.7+) | `JsonUtil` to and from maps, beans, lists; `@JsonProperty` on a user class | |
| license Jackson (up to 5.7.0) | member start with the Enterprise license | `ObjectMapper` with `JavaTimeModule` |
| woodstox-core, stax2-api | woodstox is not the JVM-wide StAX provider | StAX read and write |
| classgraph | member start with the integrity checker on | package scan |
| HikariCP | | pool configuration validates |
| jctools, agrona | | queues, maps, buffers |
| objenesis | compact serialization of a class without a no-arg constructor | instantiate without a constructor |
| jvector | vector collection: insert and nearest-neighbour search | dot product |
| commons-statistics, commons-numbers | | the binomial calls vector search makes; gamma functions |
| Hazelcast core | member, client, map, Jet job, XML config, shutdown | |

Tests of libraries a jar does not bundle are skipped, listed as "not in this jar", and do not fail the
run. jackson-annotations defaults to the version matching the newest Jackson in the jar (2.19.2 for
5.6.0, 2.22 for 5.7.2); set `SMOKE_JACKSON_ANNOTATIONS` to the application's real version.

The report goes to the console and to `build/smoke-report-<jar>.md` and `.json`. Each library row
shows the version found in the classes (verified, or identified by fingerprint), the version the
metadata claims (or the closest version with its API match, when nothing matches exactly), the
expected version (`SMOKE_EXPECT`, which `replace-dep.sh` sets), tests passed and
PASS or FAIL. A library fails if any of its tests fails or its version is not the expected one. The
run also fails if `SMOKE_EXPECT` names a library that is not found in the jar. A row
per test follows, with its time and error.

```
LIBRARY                                              VERSION IN JAR              EXPECTED  TESTS  RESULT
com.fasterxml.jackson.core:jackson-core              2.23.1 (verified)           2.23.1    3/5    FAIL
com.fasterxml.jackson.jr:jackson-jr-objects          2.23.1 (verified)           2.23.1    0/2    FAIL
license: com.fasterxml.jackson.core:jackson-core     2.18.1 (fingerprint)                  2/2    PASS
org.jctools:jctools-core                             4.0.2..4.0.7 (fingerprint)            1/1    PASS
...
FAIL: JsonUtil: JSON to map, map to JSON  -> java.lang.NoSuchMethodError: '...JsonAutoDetect$Value.construct(...)'
```

The test compiles against any 5.x jar, because version-specific APIs (vector collections, Jackson 3)
are called through reflection. Vendor jars:

| version | result |
|---|---|
| 5.7.0, 5.7.2 | PASS: 33 of 33, and 32 of 33 with 1 skipped |
| 5.6.0, 5.6.1 | PASS: 30 of 33, Jackson 3 tests skipped |
| 5.5.0, 5.5.7 | PASS: 27 of 33, no agrona or commons bundled |
| 5.3.8, 5.4.1 | FAIL: the key used here gives *Invalid License Key* at member start, so the cluster tests are skipped; the others pass. Use a key valid for these versions |
| 5.2.5 | Bundled libraries use the legacy `com.hazelcast` relocation. The patched JSON libraries passed linkage and a client smoke test against a 5.2.5 Community member on Java 8 (Azul Zulu 8u512) and Java 17. The available key was rejected at Enterprise member startup, so `bin/smoke-test.sh` skips the cluster tests; its tests of the bundled libraries run and pass. |

## Results

| version | replacement | diff | linkage | smoke |
|---|---|---|---|---|
| 5.6.0 | org.json 20250107 to 20261213 | OK | PASS | PASS |
| 5.6.0 | jackson-core, jackson-jr-objects, jackson-jr-annotation-support 2.19.2 to 2.23.1 (`com.hazelcast.shaded`) | OK | PASS | PASS with jackson-annotations 2.19 or later, FAIL with 2.18.1 |
| 5.6.0 | license Jackson: annotations 2.18.1 to 2.23, core, databind and jsr310 2.18.1 to 2.23.1 | OK | PASS | PASS |
| 5.6.0 | snakeyaml-engine 2.10 to 3.2 | OK | PASS | PASS |
| 5.6.0 | woodstox-core 7.1.1 to 7.3.0 | OK | PASS | PASS |
| 5.7.2 | org.json 20260522 to 20261213 | OK | PASS | PASS |
| 5.6.0 | negative control: classgraph 4.8.181 to 4.8.20 | OK | FAIL: 3 missing methods used by `IntegrityChecker` and Jet `ReflectionUtils` | FAIL: `NoSuchMethodError` at member start |

The negative control shows both checks catching a real incompatibility, with the static check naming
the exact methods before anything runs. The jackson-annotations failure is the one the static check
cannot see (see the risks above).

## Layout

```
bin/list-deps.sh        list bundled libraries
bin/replace-dep.sh      plan, build, diff, linkage, list, smoke
bin/smoke-test.sh       per-library smoke test and report
bin/selftest.sh         re-shade every library at its current version and compare with the vendor jar
bin/common.sh           shared helpers (finding the vendor jar and a JDK)
tools/hzjar.py          list, plan, linkage, diff (Python standard library only)
smoke/SmokeTest.java    the smoke test
smoke/logging.properties
build/                  generated Maven reactors, logs, download cache, reports (disposable)
out/                    repackaged jars
```

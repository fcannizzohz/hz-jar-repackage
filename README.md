# Repackaging the Hazelcast Enterprise shaded jar

> **Disclaimer.** This is a technical feasibility spike only. Repackaging the Hazelcast Enterprise jar
> is not a practice endorsed by Hazelcast, and a jar produced with these tools is not a Hazelcast
> artifact and is not supported by Hazelcast. Do not run it in production. The supported way to get
> an upgraded third-party library is an official Hazelcast release or patch.

`com.hazelcast:hazelcast-enterprise` ships as one shaded jar: Hazelcast's modules plus
~20 third-party libraries copied in and relocated under `com.hazelcast.shaded` (and, for the license
extractor's Jackson, `com.hazelcast.license.shaded`). Security scanners flag those libraries, and the
usual Maven fix (override the dependency version) does not work, because they are not dependencies any
more: they are classes inside the vendor jar.

This folder has tools to:

1. **list** what is bundled, with real versions;
2. **replace** one or more bundled libraries with newer versions, re-shaded with the vendor's exact
   relocation so the result is a drop-in jar;
3. **prove** the result: byte diff, static binary-compatibility (linkage) check, and a smoke test that
   starts an Enterprise member and a client from the new jar.

Everything is local: nothing is published or installed into `~/.m2`.

## Requirements

- Maven 3.9+, Python 3.9+ (standard library only), a JDK 17 or 21 for the smoke test (picked
  automatically on macOS, override with `SMOKE_JAVA_HOME`).
- Network access to Maven Central (original library jars) and, for the vendor jar if it is not in
  `~/.m2` yet, the Hazelcast repository from your `settings.xml`.
- `HZ_LICENSEKEY` exported with an Enterprise license for the smoke test (the member will not start
  without one). It is passed to the member config in memory only.

## Quick start

All commands run from this folder. Export the license once: `export HZ_LICENSEKEY=...`.
By default the tools work on `hazelcast-enterprise` 5.6.0 from `~/.m2`. Use `HZ_VERSION=5.5.7` for
another version, or `HZ_JAR=/path/to/hazelcast-enterprise-x.y.z.jar` for a specific jar (for example
the one the customer deploys).

### Use a different Hazelcast version

Every command takes the version from `HZ_VERSION`, or the jar from `HZ_JAR`. The default is 5.6.0.

```bash
# a released version: taken from ~/.m2, or downloaded with Maven (your settings.xml must reach
# the Hazelcast repository)
HZ_VERSION=5.7.0 bin/list-deps.sh
HZ_VERSION=5.7.0 bin/replace-dep.sh org.json:json:20261213
HZ_VERSION=5.7.0 bin/smoke-test.sh                 # baseline: that version's vendor jar

# or set it once for the shell session
export HZ_VERSION=5.5.7
bin/list-deps.sh && bin/selftest.sh

# a jar file you already have (the version is read from the jar)
HZ_JAR=/path/to/hazelcast-enterprise-5.6.1.jar bin/replace-dep.sh org.json:json:20261213
bin/list-deps.sh /path/to/hazelcast-enterprise-5.6.1.jar
```

Bundled libraries and their versions change between releases, so run `bin/list-deps.sh` for the
version you target before choosing what to replace. Run `bin/selftest.sh` once per new version: it
proves the relocation rules still reproduce that version's vendor jar. The output jar name carries
the version (`out/hazelcast-enterprise-5.7.0-json-20261213.jar`), so jars for different versions
don't overwrite each other.

### See what is bundled

```bash
bin/list-deps.sh
```

Pick the library to upgrade from the `artifact` column. Note its `relocated under` value if it is
listed twice (jackson-core).

### Replace one library

```bash
bin/replace-dep.sh org.json:json:20261213
```

The argument is `groupId:artifactId:newVersion`. One command builds the jar and runs every check:
diff against the vendor jar, linkage check, listing of the new jar, smoke test. It ends with:

```
== summary for out/hazelcast-enterprise-5.6.0-json-20261213.jar
   diff:    OK
   linkage: PASS
   smoke:   PASS
```

The new jar is `out/hazelcast-enterprise-<version>-<label>.jar`. The exit code is 0 only if all
checks pass.

More examples:

```bash
# a library bundled twice: choose the copy with @prefix
bin/replace-dep.sh com.fasterxml.jackson.core:jackson-core:2.23.1@com.hazelcast.shaded

# libraries that belong together go in one call; --label names the output jar
bin/replace-dep.sh --label jackson-2.23.1 \
  com.fasterxml.jackson.core:jackson-core:2.23.1@com.hazelcast.shaded \
  com.fasterxml.jackson.jr:jackson-jr-objects:2.23.1 \
  com.fasterxml.jackson.jr:jackson-jr-annotation-support:2.23.1

# build and check only, no smoke test (no license needed)
bin/replace-dep.sh --no-smoke org.snakeyaml:snakeyaml-engine:3.2

# a specific vendor jar
HZ_JAR=/path/to/hazelcast-enterprise-5.6.0.jar bin/replace-dep.sh org.json:json:20261213
```

### Run the tests on a jar

```bash
# the vendor jar (the baseline)
bin/smoke-test.sh

# a repackaged jar
bin/smoke-test.sh out/hazelcast-enterprise-5.6.0-json-20261213.jar

# also assert versions: g:a:v, comma separated, @prefix for one copy
SMOKE_EXPECT=org.json:json:20261213 bin/smoke-test.sh out/hazelcast-enterprise-5.6.0-json-20261213.jar

# with the application's own jackson-annotations version (default: matches the jar's Jackson)
SMOKE_JACKSON_ANNOTATIONS=2.18.1 bin/smoke-test.sh out/hazelcast-enterprise-5.6.0-jackson-2.23.1.jar
```

The report prints to the console and is written to `build/smoke-report-<jar>.md` and `.json`.

The other checks can also run on their own:

```bash
# linkage check of a jar against the vendor jar, for the library's relocated package
python3 tools/hzjar.py linkage out/hazelcast-enterprise-5.6.0-json-20261213.jar \
  --target com/hazelcast/shaded/org/json/ --baseline ~/.m2/repository/com/hazelcast/hazelcast-enterprise/5.6.0/hazelcast-enterprise-5.6.0.jar

# entry-by-entry diff of two jars
python3 tools/hzjar.py diff ~/.m2/repository/com/hazelcast/hazelcast-enterprise/5.6.0/hazelcast-enterprise-5.6.0.jar \
  out/hazelcast-enterprise-5.6.0-json-20261213.jar

# prove the recipe: re-shade each library at its current version and compare with the vendor jar (~6 min)
bin/selftest.sh
bin/selftest.sh org.json:json        # just one library
```

## 1. Listing the bundled libraries: `bin/list-deps.sh`

Sources of truth, in order:

- `META-INF/maven/<g>/<a>/pom.properties` left in the jar by the shade plugin;
- `THIRD-PARTY.txt` (Hazelcast's license report) for libraries whose pom.properties was stripped;
- the classes themselves: each original library jar is fetched and its classes are located in the
  vendor jar under every `.../shaded/` prefix. The API of each class (hierarchy, field and method
  descriptors, with the relocation prefix removed) is compared with the declared version. When it does
  not match, or no version is declared, nearby versions are tried and the best match is reported.

Output for 5.6.0 (abridged):

```
artifact                                                version   version from     relocated under                classes  check
com.fasterxml.jackson.core:jackson-core                 2.19.2    pom.properties   com.hazelcast.license.shaded   176/211  API differs (94%) looks like 2.18.1 (100%)
com.fasterxml.jackson.core:jackson-core                 2.19.2    pom.properties   com.hazelcast.shaded           211/211  verified
com.fasterxml.jackson.core:jackson-databind             2.18.1    pom.properties   com.hazelcast.license.shaded   789/789  verified
com.fasterxml.woodstox:woodstox-core                    7.1.1     pom.properties   com.hazelcast.shaded           941/941  verified
org.jctools:jctools-core                                ?         unknown          com.hazelcast.shaded           154/356  looks like 4.0.2..4.0.7 (100%)
org.objenesis:objenesis                                 ?         unknown          com.hazelcast.shaded           43/44    looks like 3.2..3.4 (100%)
org.snakeyaml:snakeyaml-engine                          2.10      pom.properties   com.hazelcast.shaded           221/221  verified
...
```

Things worth knowing that the listing surfaces for 5.6.0:

- **jackson-core is bundled twice.** The `com.hazelcast.shaded` copy is 2.19.2; the
  `com.hazelcast.license.shaded` copy (used by the license extractor with jackson-databind 2.18.1) is
  **2.18.1**. A jar can hold only one `META-INF/maven/com.fasterxml.jackson.core/jackson-core/pom.properties`,
  so a scanner that reads metadata reports 2.19.2 for both. `bin/selftest.sh` confirms 2.18.1: re-shading
  2.18.1 at that location reproduces the vendor classes exactly.
- **jctools and objenesis have no metadata.** The API fingerprint narrows them to a range;
  `bin/selftest.sh` pins them (jctools **4.0.5**, objenesis **3.4** reproduce byte for byte).
- isorelax and xsdlib metadata comes from woodstox-core, which embeds them under its own
  `com.ctc.wstx.shaded` package; they are replaced with woodstox.
- THIRD-PARTY.txt lists commons-math3, commons-rng and other commons-numbers modules that are not in the
  jar (they were minimised away).

A JSON copy of the analysis is written to `build/deps-<jar>.json`.

## 2. Replacing a library: `bin/replace-dep.sh`

```bash
bin/replace-dep.sh groupId:artifactId:newVersion[@relocation.prefix] [...] [--label name] [--no-smoke]
```

`@prefix` chooses one copy when a library is bundled more than once; without it every copy is
replaced. Libraries that belong together should be replaced together (all of Jackson at one prefix).

`tools/hzjar.py plan` generates a small Maven reactor in `build/repack-<label>/` (inspect it, it is
plain Maven):

```
relocated-N   maven-shade-plugin over the NEW library jar(s) only, with the vendor's relocations
              -> com/hazelcast/shaded/... classes of the new version
repackaged    maven-shade-plugin over [vendor jar  minus  every entry of the old version] + relocated-N
              no relocation at this stage, so Hazelcast's own classes are copied byte for byte
```

Why two stages: relocating in one pass over the vendor jar would run Hazelcast's own bytecode through
the relocator again. Here only the new library is rewritten.

How the vendor's relocation is reconstructed (`vendor_relocation_rules` in `tools/hzjar.py`):

- patterns are the relocated package roots found in the vendor jar cut at three segments
  (`com.ctc.wstx`, `com.fasterxml.jackson`, `org.json`, ...). The cut matters: shade also rewrites
  string constants that start with a pattern (woodstox property names such as `com.ctc.wstx.normalizeLFs`,
  Jackson's `PackageVersion` group id), and finer patterns leave those strings unrelocated;
- packages that the vendor's relocated classes still reference *unrelocated* become excludes
  (Hazelcast keeps `com.fasterxml.jackson.annotation` public so users can annotate their own classes);
- multi-release entries (`META-INF/versions/N/...`) are relocated with `rawString` patterns. Plain
  maven-shade-plugin does not relocate them (MSHADE-406); Hazelcast's own build uses the same
  workaround in `hazelcast-parent/pom.xml`;
- `META-INF/services` files of the new library are bundled only if the vendor jar carried them.
  Hazelcast deliberately drops woodstox's `javax.xml.stream.*` providers so woodstox never becomes the
  JVM-wide StAX implementation; an upgraded woodstox keeps that behaviour;
- the vendor's manifest (OSGi headers, `Multi-Release`, `Main-Class`, `Automatic-Module-Name`) is kept
  byte for byte; `LICENSE`/`NOTICE`/`DEPENDENCIES` are filtered like the vendor build does.

New transitive dependencies of the new version are *not* bundled; the plan prints a warning when the
new version declares one that the vendor jar does not contain.

The output is `out/hazelcast-enterprise-<version>-<label>.jar`. The script then runs:

| step    | what it proves                                                                                                       |
|---------|----------------------------------------------------------------------------------------------------------------------|
| diff    | every entry outside the replaced library and its metadata is byte-identical to the vendor jar                        |
| linkage | every class, method and field that Hazelcast (and the other bundled libraries) reference in the new library exists, and no concrete class misses an abstract method of a replaced supertype; only findings the vendor jar does not already have are reported. Members inherited from JDK types are checked against the JDK's jmods |
| list    | the new jar's listing shows the new version, verified                                                                |
| smoke   | `bin/smoke-test.sh` on the new jar: the per-library tests and report, with the replaced libraries' expected versions |

## 3. Smoke test: `bin/smoke-test.sh [jar]`

`smoke/SmokeTest.java` runs with the jar under test as the only Hazelcast jar on the classpath
(single-file source launch, no build). Without an argument it tests the vendor jar, which is the
baseline. It needs `HZ_LICENSEKEY`.

The tests are organised **by bundled library**. Each library gets two kinds of test:

- **hazelcast**: Hazelcast code that uses the library, found from the jar's bytecode references (for
  example `YamlConfigSchemaValidator` uses everit and org.json, `LicenseExtractorV7` uses the
  license-shaded Jackson, `ReflectiveCompactSerializer` uses objenesis through `InstanceCreationUtil`,
  `PartitionLimitEstimatingSearcher` uses commons-statistics). These are the production paths.
- **direct**: the relocated library API itself (`com.hazelcast.shaded.*`), called through reflection so
  a missing or changed API fails one test, not the whole run.

| library | hazelcast tests | direct tests |
|---|---|---|
| snakeyaml-engine | YAML member and client config, anchors and aliases, member start | load with anchors, dump round trip |
| org.json, everit-json-schema | invalid YAML config rejected by schema validation | parse and navigate JSON; validate good and bad documents against a schema |
| jackson-core | `HazelcastJsonValue` queries on nested attributes and arrays, sorted index on a JSON attribute | streaming parser and generator |
| jackson-jr-objects | `JsonUtil` JSON to maps, beans and lists | |
| jackson-jr-annotation-support | `JsonUtil` honours `@JsonProperty` on a user class | |
| license-shaded jackson (annotations, core, databind, jsr310) | member start with the Enterprise license | `ObjectMapper` with `JavaTimeModule` round trip |
| woodstox-core, stax2-api | woodstox must not become the JVM-wide StAX provider | StAX read through the stax2 reader, StAX write |
| classgraph | member start with the integrity checker on | scan a package |
| HikariCP | | pool configuration validates |
| jctools | | MPSC queue, non-blocking map |
| agrona | | primitive map, expandable buffer |
| objenesis | compact serialization of a class without a no-arg constructor | instantiate without a constructor |
| jvector | vector collection: put documents, nearest-neighbour search | dot product |
| commons-statistics, commons-numbers | | the binomial calls vector search makes; gamma and regularized gamma (continued fraction) |
| Hazelcast core | member, client, map, Jet job, XML config, shutdown | |

The catalogue covers what different Hazelcast versions bundle. 5.7 moved to Jackson 3
(`tools.jackson`, with a Jackson 2 core and databind still bundled) and dropped the license-shaded
Jackson copy. Tests of libraries a jar does not bundle are skipped and the report lists them as "not
in this jar"; they do not fail the run.

The classpath also carries `jackson-annotations` and `slf4j-api`, as a typical application would.
Hazelcast leaves `com.fasterxml.jackson.annotation` unrelocated, so the annotations come from the
application. The default is the version matching the newest Jackson in the jar under test (2.19.2 for
5.6.0, 2.22 for 5.7.2). Set `SMOKE_JACKSON_ANNOTATIONS` to the version the application really uses. Without slf4j-api the vendor jar's vector collections and
JDBC data connections fail: the bundled jvector and HikariCP log through an unrelocated `org.slf4j`.

**Hazelcast versions.** The test compiles against any 5.x jar: APIs that only some versions have
(vector collections, Jackson 3) are called through reflection. Smoke test of the vendor jars:

| version | result | notes |
|---|---|---|
| 5.7.0, 5.7.2 | PASS (33 and 32 of 33, 0 and 1 skipped) | Jackson 3 for JSON; no license-shaded Jackson |
| 5.6.0, 5.6.1 | PASS (30 of 33, 3 skipped) | Jackson 3 tests skipped |
| 5.5.0, 5.5.7 | PASS (27 of 33, 6 skipped) | no agrona or commons bundled yet |
| 5.3.8, 5.4.1 | FAIL at member start: *Invalid License Key* | the key tested with is not accepted by these versions; the library tests that need no cluster pass, the cluster tests are skipped. Run with a key valid for them (`HZ_LICENSEKEY=... bin/smoke-test.sh`) |
| 5.2.x | nothing to test | third-party libraries are not shaded into the jar; they are ordinary Maven dependencies |

, plus `build/smoke-report-<jar>.md` and `.json`. One row per library with:
the version in the jar (from the dependency listing: verified against the classes, or identified by
fingerprint), the version the metadata claims, the expected version (`SMOKE_EXPECT`, which
`replace-dep.sh` sets), tests passed, and PASS/FAIL. A library fails when any of its tests fails or
its version is not the expected one. Then one row per test with its time and error.

```
LIBRARY                                                        VERSION IN JAR               EXPECTED   TESTS   RESULT
com.fasterxml.jackson.core:jackson-core                        2.23.1 (verified)            2.23.1     3/4     FAIL
com.fasterxml.jackson.jr:jackson-jr-objects                    2.23.1 (verified)            2.23.1     0/2     FAIL
license: com.fasterxml.jackson.core:jackson-core               2.18.1 (fingerprint)                    2/2     PASS
org.jctools:jctools-core                                       4.0.2..4.0.7 (fingerprint)              1/1     PASS
...
FAIL: JsonUtil: JSON to map and back  -> java.lang.NoSuchMethodError: '...JsonAutoDetect$Value.construct(...)'
```

## 4. Self-test of the recipe: `bin/selftest.sh`

For every bundled library, re-shade the *same* version through `replace-dep.sh` and compare with the
vendor jar. For 5.6.0 every library copy reproduces the vendor classes byte for byte. Two footnotes:
jctools also gains the packages the vendor build filtered out, and for the license-shaded jackson-core
only its `pom.properties` differs (it now says 2.18.1, which is the truth). This is the evidence that the
generated relocation rules are the vendor's rules, so an upgrade changes the library and nothing else.

## Results on 5.6.0

| replacement                                                                | diff | linkage | smoke |
|----------------------------------------------------------------------------|------|---------|-------|
| org.json 20250107 -> 20261213                                              | OK   | PASS    | PASS  |
| 5.7.2: org.json 20260522 -> 20261213                                       | OK   | PASS    | PASS  |
| jackson-core, jackson-jr-objects, jackson-jr-annotation-support 2.19.2 -> 2.23.1 (`com.hazelcast.shaded`) | OK | PASS | PASS with the application's jackson-annotations 2.19 or later; **FAIL** with 2.18.1 (see below) |
| jackson-annotations 2.18.1 -> 2.23, jackson-core/databind/datatype-jsr310 2.18.1 -> 2.23.1 (`com.hazelcast.license.shaded`) | OK | PASS | PASS |
| snakeyaml-engine 2.10 -> 3.2                                               | OK   | PASS    | PASS  |
| woodstox-core 7.1.1 -> 7.3.0                                               | OK   | PASS    | PASS  |
| negative control: classgraph 4.8.181 -> 4.8.20 (a downgrade)               | OK   | **FAIL**: 3 missing methods used by `IntegrityChecker` and Jet `ReflectionUtils` | **FAIL**: `NoSuchMethodError` at member start |

The negative control shows both checks catching a real incompatibility, and the static check naming
the exact methods before anything runs.

The per-library smoke tests found one incompatibility that the static check cannot see. Hazelcast
leaves `com.fasterxml.jackson.annotation` unrelocated, so `JsonUtil` uses whatever
`jackson-annotations` the *application* has on its classpath. The vendor jar works with 2.18.1.
After upgrading the bundled jackson-jr to 2.23.1, `JsonUtil` fails with `NoSuchMethodError` on
`JsonAutoDetect$Value.construct` unless the application's jackson-annotations is 2.19 or later. An
upgrade of a bundled library can therefore force an upgrade in the customer's application.

In 5.7.2, `JsonUtil.toJson` rejects the map that `JsonUtil.mapFrom` returns (a jackson-jr 3
`DeferredMap`), in the vendor jar too. The smoke test serialises a plain map instead.

Things the smoke tests show about the vendor jar itself (5.6.0): commons-statistics is bundled without
commons-rng, and commons-numbers-fraction without commons-numbers-core. The methods Hazelcast calls
work, but `Fraction` cannot be loaded and reflecting over the distribution classes fails.

## Risks and limits (read before using this for a customer)

- **Not endorsed, not supported.** See the disclaimer at the top: repackaging is not a practice
  Hazelcast endorses, and the repackaged jar is not supported. It is not the artifact Hazelcast built
  and tested. This spike only shows the technical feasibility.
- **Licensing.** Check the customer's Enterprise agreement before modifying and redistributing the
  binary internally. The new libraries' own licenses apply (new license files they ship are added);
  `THIRD-PARTY.txt` and `attribution.txt` inside the jar are *not* updated and will be stale.
- **Binary compatibility is not behavioural compatibility.** The linkage check catches missing
  classes, methods, fields and abstract methods. It cannot see changed defaults or semantics, code
  reached by reflection or by class name strings, or changed serialised formats. It also only checks
  references into the jar: requirements the new version puts on libraries *outside* the jar (such as
  the application's jackson-annotations, see above) are found only by the smoke tests. The smoke test covers
  the main code paths only. Run the customer's own regression and performance suites on the
  repackaged jar; major-version upgrades (e.g. snakeyaml-engine 3.x) deserve extra care even when
  both checks pass.
- **Metadata.** Only one `pom.properties` per artifact fits in a jar. When a library is bundled twice
  and only one copy is replaced, the metadata now describes the replaced copy (the plan warns).
  Scanners that rely on metadata will be wrong about the other copy, as they already are for the vendor
  jar.
- **Signed jars.** The 5.6.0 jar is not signed (no `META-INF/*.SF`). If a future one is, repackaging
  necessarily invalidates the signature; signature files are dropped rather than left invalid.
- **Filtered libraries.** When the vendor bundled only part of a library (jctools), the replacement
  bundles all of the new version. Harmless, but the jar grows.
- **Scope tested.** Hazelcast Enterprise 5.6.0, on Temurin 21 (macOS). Other versions should work
  (everything is derived from the jar), but run `bin/selftest.sh` against them first. Mixing repackaged
  and vendor members in one cluster was not tested.

## Layout

```
bin/list-deps.sh       list bundled libraries
bin/replace-dep.sh     plan, build, diff, linkage, list, smoke
bin/smoke-test.sh      member + client smoke test
bin/selftest.sh        re-shade every library at its current version, compare with the vendor jar
tools/hzjar.py         the logic (list, plan, linkage, diff), Python standard library only
smoke/SmokeTest.java   the smoke test
build/                 generated Maven reactors, logs, download cache (disposable)
out/                   repackaged jars
```

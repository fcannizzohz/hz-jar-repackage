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

## Risks and potential issues of shipping custom dependencies

Read this before using a repackaged jar anywhere. Each point is marked:

- **[verified]**: demonstrated in this spike, with the evidence named;
- **[not tested]**: a known gap, neither confirmed nor ruled out.

Each point also says whether it would still be a risk if Hazelcast shipped an **unshaded jar**: the
same jar with the third-party libraries as ordinary Maven dependencies, which the customer upgrades
by overriding versions in their own build. In short, an unshaded jar would remove the packaging risks
(modified binary, metadata, signatures, missing dependencies). It would keep the risks of running a
library version Hazelcast did not test, and it would add classpath conflicts with the application.

### Support and ownership

- **No vendor support.** A repackaged jar is not the artifact Hazelcast built and tested, and
  Hazelcast does not support it (see the disclaimer). Whoever deploys it owns it, including every
  rebuild for later Hazelcast releases and every incident in which a replaced library could be
  involved.

  **Unshaded jar:** smaller, but still there. Hazelcast's jar would be unchanged, but the combination of Hazelcast with the overridden library version would be one Hazelcast never tested. Whether that is supported is a question for Hazelcast; this spike did not check its policy.

- **It no longer matches the published artifact.** [verified] The jar's bytes differ from the vendor
  jar (`bin/replace-dep.sh` lists every changed entry). Checksum pinning, SBOMs, provenance
  attestations, or repository policies that verify vendor artifacts will flag it or reject it.

  **Unshaded jar:** no. Hazelcast's jar keeps its published checksum, and the new library is its upstream's own published artifact.

- **Licence terms.** Check the Enterprise agreement before modifying the binary or distributing the
  modified copy, even internally. The replaced libraries' own licences apply. This is not legal
  advice.

  **Unshaded jar:** mostly no. The Hazelcast binary is not modified. The replaced libraries' licences still apply.

### Runtime compatibility

- **Missing classes or methods break at first use, not at build time.** [verified] Negative
  control: downgrading classgraph to 4.8.20 left 3 methods that `IntegrityChecker` and Jet call
  missing. The member then failed with `NoSuchMethodError` at start. The JVM loads classes lazily, so
  a break in a library used by an optional feature (JDBC data connections use HikariCP, vector
  collections use jvector) shows up only when that feature is first used. The linkage check
  (`hzjar.py linkage`) finds these statically. Run it on every replacement.

  **Unshaded jar:** yes, the same. Maven resolves a version override without checking that the classes and methods Hazelcast calls still exist, so the same `NoSuchMethodError` would surface at first use. A linkage check is needed either way.

- **Requirements on libraries outside the jar.** [verified] Hazelcast leaves some packages
  unrelocated, so the application supplies them:
  - `com.fasterxml.jackson.annotation`: with the bundled jackson-jr upgraded from 2.19.2 to 2.23.1
    and the application on jackson-annotations 2.18.1, Jet's `JsonUtil` fails with `NoSuchMethodError`
    on `JsonAutoDetect$Value.construct`. The vendor jar works with 2.18.1.
  - `org.slf4j`: the bundled HikariCP and jvector need slf4j-api. Without it, the *vendor* 5.6.0 jar
    fails with `NoClassDefFoundError: org/slf4j/LoggerFactory` when a vector collection or a JDBC pool
    is used.

  An upgrade inside the jar can therefore force an upgrade in the customer's application. The linkage
  check does not see this, because it only checks references into the jar. Only the smoke tests, and
  the customer's own tests, do.

  **Unshaded jar:** yes, and wider. Without shading, every bundled library sits on the application's classpath, and Maven picks one version for Hazelcast and the application together. A version conflict could then hit any of the ~20 libraries, not only `jackson-annotations` and `slf4j`. Isolating Hazelcast from the application's versions is what relocation is for.

- **Behaviour changes pass every static check.** [verified] Changed defaults, parsing rules or
  output formats keep every signature intact. For example, in 5.7.2 `JsonUtil.toJson` rejects the map
  that `JsonUtil.mapFrom` returns (a jackson-jr 3 `DeferredMap`). This is a vendor-jar behaviour,
  shown here only to illustrate a change that the linkage check cannot catch. Code reached by
  reflection or by class names in strings is not checked either.

  **Unshaded jar:** yes, the same. The new code runs either way.

- **Major version jumps.** [not tested] snakeyaml-engine 2.10 to 3.2 passed the diff, the linkage
  check and the smoke test. Its release notes and behavioural changes were not reviewed. Treat major
  upgrades as code changes that need the customer's full regression suite.

  **Unshaded jar:** yes, the same.

- **New transitive dependencies are not bundled.** [verified] `plan` warns when a new version
  declares a dependency the jar lacks, but does not add it. The vendor jar already has such gaps:
  5.6.0 bundles commons-statistics without commons-rng, and commons-numbers-fraction without
  commons-numbers-core. The methods Hazelcast calls work, but `Fraction` cannot be loaded, and
  reflecting over the distribution classes fails with `NoClassDefFoundError`.

  **Unshaded jar:** no. Maven resolves the new version's dependencies itself, although they can conflict with other versions on the classpath.

- **Different classes run on different JDKs.** [verified] The jar is multi-release. Hazelcast's own
  classes target Java 17. jackson-core carries variants for Java 11, 17 and 21, and jvector's Panama
  and native vector code sits under `META-INF/versions/20` and `22`. Each JDK selects different
  classes. This spike ran on Temurin 21 only, so Java 17 and Java 22+ paths were **not tested**. A new
  library must also target Java 17 or lower; the tools do not check this. The libraries upgraded here
  are Java 8 bytecode.

  **Unshaded jar:** yes, the same. Multi-release variants and Java baselines belong to the library, not to the shading.

- **A library bundled twice.** [verified] In 5.5, 5.6 and 5.7.0, Jackson is bundled twice: under
  `com.hazelcast.shaded`, and under `com.hazelcast.license.shaded` for decoding the license
  (`LicenseExtractorV7`). Upgrading one copy leaves the other at its old version. A broken license
  copy would stop members from starting, because the license is decoded at start.

  **Unshaded jar:** no. There would be one copy per artifact. The license decoder and the rest of Hazelcast would share it, so they would get the same version.

- **Partially bundled libraries become whole.** [verified] The vendor bundles only part of some
  libraries (jctools: 154 of 356 classes in 5.7.2). A replacement bundles the whole new version: the
  jar grows, and the extra classes are not exercised by any test.

  **Unshaded jar:** not applicable. A Maven dependency always brings the whole library.

- **Service registrations.** [verified] A new version's `META-INF/services` files are bundled only if
  the vendor jar had them. This is deliberate: it keeps woodstox from becoming the JVM-wide StAX
  provider, and the smoke test checks that. A feature of the new version that depends on a new
  service registration would not be wired up.

  **Unshaded jar:** yes, the opposite risk. All of a library's `META-INF/services` registrations would be active. For example, `woodstox-core-7.3.0.jar` registers itself for `javax.xml.stream.XMLInputFactory`, `XMLOutputFactory` and `XMLEventFactory` [verified]. On the classpath, it would replace the JDK's StAX implementation for the whole application.

### Cluster, clients and data

- **The client is in the same jar.** [verified] `hazelcast-enterprise` contains the Java client, so
  client applications that use the repackaged jar get the replaced libraries too.

  **Unshaded jar:** yes, the same. Client applications would resolve the overridden version too.

- **Not tested:** clusters that mix repackaged and vendor members, rolling upgrades, persistence and
  hot restart, WAN replication, the CP subsystem, SQL, Management Center, and load or performance
  testing. The smoke test covers start-up and the main code path of each bundled library, nothing
  more.

  **Unshaded jar:** yes, the same. These gaps come from the library change, not from how it is packaged.

### Metadata, packaging and scanners

- **Security scanners may report the wrong versions.** [verified] A jar holds only one
  `pom.properties` per artifact. When a library is bundled twice and one copy is replaced, the
  metadata describes the replaced copy. Even in the vendor 5.6.0 jar, the metadata says the license
  jackson-core is 2.19.2, while its classes are 2.18.1. `THIRD-PARTY.txt` and `attribution.txt`
  are not updated by the tools and become stale.

  **Unshaded jar:** no. Scanners and SBOM tools would read the real coordinates from the build. This is the main thing an unshaded jar fixes.

- **OSGi manifest.** [verified, OSGi itself not tested] The vendor manifest is kept unchanged, and
  its `Export-Package` and `Import-Package` headers describe the original contents. The jackson-core
  2.23.1 upgrade adds 3 packages (`...fdp.v2_23_1`) and removes 1 (`...fdp.v2_19_2`), and the
  manifest does not reflect that. In an OSGi container, packages or imports that the new version needs
  may be missing.

  **Unshaded jar:** a different risk. The manifest would not be stale, but its `Import-Package` version ranges might not admit the newer library version. Not tested.

- **Signatures.** [verified] The 5.6.0 and 5.7.2 jars are not signed. If a future jar is,
  repackaging invalidates the signature. The tools drop signature files rather than leave invalid
  ones.

  **Unshaded jar:** no. Hazelcast's jar would stay intact.

### Supply chain and process

- **Libraries come from Maven Central.** [verified] The Python downloader (`hzjar.py fetch`) does
  not check checksums or signatures. Maven 3 (3.9.16 here) only warns on a checksum mismatch unless
  run with `-C` (strict checksums), and it does not check PGP signatures. Build from a vetted internal
  repository.

  **Unshaded jar:** yes, the same. Any library upgrade downloads it from a repository, and the same mitigations apply.

- **Every Hazelcast release means a rebuild.** [verified] What is bundled changes between versions:
  - 5.5 has no agrona or commons;
  - 5.7.0 moved JSON support to Jackson 3 and also bundles Jackson 2 databind;
  - 5.7.2 dropped the license-shaded Jackson copy.

  A replacement recipe for one version does not carry over: re-list, re-plan and re-test. A Hazelcast
  release or patch that fixes the same CVE replaces the custom jar.

  **Unshaded jar:** partly. Nothing would need rebuilding, but every override needs re-checking at each upgrade. A version pinned in `dependencyManagement` keeps winning, so it can silently *downgrade* a library that a later Hazelcast release had already upgraded.

- **Scope tested.** Temurin 21 on macOS; vendor jars 5.5.0 to 5.7.2 (see the version table). Five
  replacements on 5.6.0 and one on 5.7.2.

### If it is used anyway

1. Run `bin/selftest.sh` for the exact Hazelcast version, to show the recipe reproduces the vendor jar.
2. Replace the fewest libraries possible, with the smallest version jump that fixes the issue.
3. Require diff OK, linkage PASS and smoke PASS. Then run the customer's own regression, performance
   and failover tests, on every JDK version and with every JSON or annotation library version the
   applications use.
4. Do not mix repackaged and vendor members in one cluster unless that has been tested.
5. Record what was replaced, from which version to which, and why, and switch back to an official
   Hazelcast release as soon as one ships the fix.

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

The catalogue covers what different Hazelcast versions bundle. 5.7.0 moved to Jackson 3
(`tools.jackson`, with a Jackson 2 core and databind still bundled), and 5.7.2 dropped the
license-shaded Jackson copy. Tests of libraries a jar does not bundle are skipped and the report lists them as "not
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
| 5.7.0, 5.7.2 | PASS (33 and 32 of 33, 0 and 1 skipped) | Jackson 3 for JSON; 5.7.2 has no license-shaded Jackson |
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

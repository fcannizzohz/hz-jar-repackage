import com.fasterxml.jackson.annotation.JsonProperty;
import com.hazelcast.client.HazelcastClient;
import com.hazelcast.client.config.ClientConfig;
import com.hazelcast.client.config.YamlClientConfigBuilder;
import com.hazelcast.config.Config;
import com.hazelcast.config.IndexType;
import com.hazelcast.config.InMemoryXmlConfig;
import com.hazelcast.config.InMemoryYamlConfig;
import com.hazelcast.core.Hazelcast;
import com.hazelcast.core.HazelcastInstance;
import com.hazelcast.core.HazelcastJsonValue;
import com.hazelcast.function.FunctionEx;
import com.hazelcast.instance.BuildInfo;
import com.hazelcast.instance.BuildInfoProvider;
import com.hazelcast.jet.json.JsonUtil;
import com.hazelcast.jet.pipeline.Pipeline;
import com.hazelcast.jet.pipeline.Sinks;
import com.hazelcast.jet.pipeline.test.TestSources;
import com.hazelcast.map.IMap;
import com.hazelcast.query.Predicates;

import java.io.ByteArrayInputStream;
import java.io.StringReader;
import java.io.StringWriter;
import java.lang.reflect.Constructor;
import java.lang.reflect.Executable;
import java.lang.reflect.InvocationTargetException;
import java.lang.reflect.Method;
import java.lang.reflect.Modifier;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Instant;
import java.util.ArrayList;
import java.util.Collection;
import java.util.Enumeration;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Properties;
import java.util.Set;
import java.util.TreeMap;
import java.util.UUID;
import java.util.concurrent.Callable;
import java.util.concurrent.TimeUnit;

/**
 * Smoke test for a (re)packaged Hazelcast Enterprise jar, organised by bundled library.
 *
 * Every bundled third-party library has its own tests:
 *   - "hazelcast" tests go through Hazelcast code that uses the library, the paths that matter in
 *     production (YAML config, JSON queries, Jet JSON, vector search, compact serialization ...);
 *   - "direct" tests call the relocated library API (com.hazelcast.shaded.*) through reflection, so
 *     a missing or changed API shows up as one failed test instead of a compile error.
 * The report lists every library with the version recorded in the jar, the expected version
 * (SMOKE_EXPECT), the tests that cover it and PASS/FAIL, then every test.
 *
 * Run: bin/smoke-test.sh [jar]. Needs HZ_LICENSEKEY. Optional: SMOKE_EXPECT=g:a:v,... and
 * -Dsmoke.report=path.md (a .json twin is written next to it).
 */
public class SmokeTest {

    /** Where the bundled libraries live: com.hazelcast.shaded, or com.hazelcast itself in 5.2.x. */
    static final String S = !packagePresent("com.hazelcast.shaded") && packagePresent("com.hazelcast.org.json")
            ? "com.hazelcast." : "com.hazelcast.shaded.";
    static final String LS = "com.hazelcast.license.shaded.";
    static final String CORE = "com.hazelcast:hazelcast-enterprise";
    static final String LIC = "license: ";

    /** A bundled library: report key, Maven coordinates (version lookup), relocated package, why Hazelcast has it. */
    record Lib(String key, String ga, String pkg, String usedFor) { }

    static final List<Lib> LIBS = List.of(
            new Lib(CORE, CORE, "com.hazelcast.core", "Hazelcast itself: member, client, map, Jet"),
            new Lib("org.snakeyaml:snakeyaml-engine", "org.snakeyaml:snakeyaml-engine", S + "org.snakeyaml.engine",
                    "YAML member and client configuration"),
            new Lib("org.json:json", "org.json:json", S + "org.json", "YAML-to-JSON conversion for config schema validation"),
            new Lib("com.github.erosb:everit-json-schema", "com.github.erosb:everit-json-schema", S + "org.everit.json.schema",
                    "YAML config schema validation"),
            new Lib("com.fasterxml.jackson.core:jackson-core", "com.fasterxml.jackson.core:jackson-core",
                    S + "com.fasterxml.jackson.core", "HazelcastJsonValue queries and indexes, Jet JSON"),
            new Lib("com.fasterxml.jackson.jr:jackson-jr-objects", "com.fasterxml.jackson.jr:jackson-jr-objects",
                    S + "com.fasterxml.jackson.jr.ob", "Jet JsonUtil (JSON to maps and beans)"),
            new Lib("com.fasterxml.jackson.jr:jackson-jr-annotation-support", "com.fasterxml.jackson.jr:jackson-jr-annotation-support",
                    S + "com.fasterxml.jackson.jr.annotationsupport", "Jet JsonUtil honouring user Jackson annotations"),
            new Lib("com.fasterxml.jackson.core:jackson-databind", "com.fasterxml.jackson.core:jackson-databind",
                    S + "com.fasterxml.jackson.databind", "bundled since 5.7 (no direct use by Hazelcast classes found)"),
            new Lib("tools.jackson.core:jackson-core", "tools.jackson.core:jackson-core", S + "tools.jackson.core",
                    "Jackson 3 (5.7+): HazelcastJsonValue queries and indexes, Jet JSON"),
            new Lib("tools.jackson.core:jackson-databind", "tools.jackson.core:jackson-databind", S + "tools.jackson.databind",
                    "Jackson 3 (5.7+): used by jackson-jr"),
            new Lib("tools.jackson.jr:jackson-jr-objects", "tools.jackson.jr:jackson-jr-objects", S + "tools.jackson.jr.ob",
                    "Jackson 3 (5.7+): Jet JsonUtil (JSON to maps and beans)"),
            new Lib("tools.jackson.jr:jackson-jr-annotation-support", "tools.jackson.jr:jackson-jr-annotation-support",
                    S + "tools.jackson.jr.annotationsupport", "Jackson 3 (5.7+): Jet JsonUtil honouring user Jackson annotations"),
            new Lib(LIC + "com.fasterxml.jackson.core:jackson-annotations", "com.fasterxml.jackson.core:jackson-annotations",
                    LS + "com.fasterxml.jackson.annotation", "license key decoding (LicenseExtractorV7)"),
            new Lib(LIC + "com.fasterxml.jackson.core:jackson-core", "com.fasterxml.jackson.core:jackson-core",
                    LS + "com.fasterxml.jackson.core", "license key decoding (LicenseExtractorV7)"),
            new Lib(LIC + "com.fasterxml.jackson.core:jackson-databind", "com.fasterxml.jackson.core:jackson-databind",
                    LS + "com.fasterxml.jackson.databind", "license key decoding (LicenseExtractorV7)"),
            new Lib(LIC + "com.fasterxml.jackson.datatype:jackson-datatype-jsr310", "com.fasterxml.jackson.datatype:jackson-datatype-jsr310",
                    LS + "com.fasterxml.jackson.datatype.jsr310", "license key decoding (dates)"),
            new Lib("com.fasterxml.woodstox:woodstox-core", "com.fasterxml.woodstox:woodstox-core", S + "com.ctc.wstx",
                    "XML rewriting of persisted dynamic configuration"),
            new Lib("org.codehaus.woodstox:stax2-api", "org.codehaus.woodstox:stax2-api", S + "org.codehaus.stax2",
                    "API used by woodstox"),
            new Lib("io.github.classgraph:classgraph", "io.github.classgraph:classgraph", S + "io.github.classgraph",
                    "integrity checker, Jet classpath scanning"),
            new Lib("com.zaxxer:HikariCP", "com.zaxxer:HikariCP", S + "com.zaxxer.hikari", "JDBC data connection pool"),
            new Lib("org.jctools:jctools-core", "org.jctools:jctools-core", S + "org.jctools", "TPC engine queues"),
            new Lib("org.agrona:agrona", "org.agrona:agrona", S + "org.agrona", "collections and buffers of bundled code"),
            new Lib("org.objenesis:objenesis", "org.objenesis:objenesis", S + "org.objenesis",
                    "compact serialization of classes without a no-arg constructor"),
            new Lib("io.github.jbellis:jvector-base", "io.github.jbellis:jvector-base", S + "io.github.jbellis.jvector",
                    "vector collection index and search"),
            new Lib("org.apache.commons:commons-numbers-fraction", "org.apache.commons:commons-numbers-fraction",
                    S + "org.apache.commons.numbers.fraction", "used by commons-statistics"),
            new Lib("org.apache.commons:commons-numbers-gamma", "org.apache.commons:commons-numbers-gamma",
                    S + "org.apache.commons.numbers.gamma", "used by commons-statistics"),
            new Lib("org.apache.commons:commons-statistics-distribution", "org.apache.commons:commons-statistics-distribution",
                    S + "org.apache.commons.statistics.distribution", "vector search partition limit estimation")
    );

    enum Status { PASS, FAIL, SKIP }

    static final class Result {
        final String name;
        final String kind;
        final List<String> libs;
        Status status;
        String detail = "";
        long millis;

        Result(String name, String kind, List<String> libs) {
            this.name = name;
            this.kind = kind;
            this.libs = libs;
        }
    }

    static final class Skip extends RuntimeException {
        Skip(String m) {
            super(m);
        }
    }

    static final List<Result> RESULTS = new ArrayList<>();
    /** library key -> "version (how it was established)", from bin/smoke-test.sh (-Dsmoke.versions). */
    static final Properties VERIFIED = new Properties();
    static HazelcastInstance member;
    static HazelcastInstance client;

    static <T> T test(String name, String kind, List<String> libs, Callable<T> body) {
        // Hazelcast versions bundle different libraries (5.7 moved to Jackson 3 and dropped the license-shaded copy):
        // a direct test of a library that is not in this jar is skipped, and a Hazelcast test is attributed only
        // to the libraries that are.
        List<String> missing = libs.stream().filter(k -> !bundled(k)).toList();
        if (!missing.isEmpty()) {
            if (kind.equals("direct")) {
                Result r = new Result(name, kind, libs);
                r.status = Status.SKIP;
                r.detail = "not bundled in this jar: " + String.join(", ", shortNames(missing));
                RESULTS.add(r);
                System.out.println(">> [" + String.join(", ", shortNames(libs)) + "] " + name);
                System.out.println("   SKIP  " + r.detail);
                return null;
            }
            libs = libs.stream().filter(k -> !missing.contains(k)).toList();
        }
        Result r = new Result(name, kind, libs);
        RESULTS.add(r);
        long t0 = System.nanoTime();
        System.out.println(">> [" + String.join(", ", shortNames(libs)) + "] " + name);
        try {
            T v = body.call();
            r.status = Status.PASS;
            System.out.println("   PASS" + (r.detail.isEmpty() ? "" : "  " + r.detail));
            return v;
        } catch (Skip s) {
            r.status = Status.SKIP;
            r.detail = s.getMessage();
            System.out.println("   SKIP  " + s.getMessage());
            return null;
        } catch (Throwable t) {
            Throwable c = unwrap(t);
            r.status = Status.FAIL;
            r.detail = c.toString();
            System.out.println("   FAIL  " + c);
            c.printStackTrace(System.out);
            return null;
        } finally {
            r.millis = TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - t0);
        }
    }

    static void note(String s) {
        RESULTS.get(RESULTS.size() - 1).detail = s;
    }

    static void needCluster() {
        if (member == null || client == null) {
            throw new Skip("no running member/client (an earlier test failed)");
        }
    }

    static void check(boolean cond, String msg) {
        if (!cond) {
            throw new AssertionError(msg);
        }
    }

    static List<String> L(String... keys) {
        return List.of(keys);
    }

    public static void main(String[] args) throws Exception {
        String license = firstNonEmpty(System.getProperty("hazelcast.enterprise.license.key"), System.getenv("HZ_LICENSEKEY"));
        if (license == null) {
            System.out.println("FAIL: no license key. Set HZ_LICENSEKEY (or -Dhazelcast.enterprise.license.key) and re-run.");
            System.exit(2);
        }
        String vf = System.getProperty("smoke.versions");
        if (vf != null && Files.isReadable(Path.of(vf))) {
            try (var in = Files.newBufferedReader(Path.of(vf))) {
                VERIFIED.load(in);
            }
        }
        String cluster = "smoke-" + UUID.randomUUID().toString().substring(0, 8);
        int port = 5900 + (int) (Math.random() * 90);
        URL jar = Hazelcast.class.getProtectionDomain().getCodeSource().getLocation();
        BuildInfo bi = BuildInfoProvider.getBuildInfo();
        System.out.println("Jar under test : " + jar);
        System.out.println("Hazelcast      : " + bi.getVersion() + " (build " + bi.getBuild() + ", enterprise=" + bi.isEnterprise() + ")");
        System.out.println("Java           : " + System.getProperty("java.vendor") + " " + System.getProperty("java.version"));
        System.out.println();

        // ---------------- configuration: snakeyaml-engine, org.json, everit-json-schema ----------------
        test("invalid YAML member config is rejected by schema validation", "hazelcast",
                L("org.snakeyaml:snakeyaml-engine", "org.json:json", "com.github.erosb:everit-json-schema"), () -> {
                    try {
                        new InMemoryYamlConfig("hazelcast:\n  network:\n    port:\n      port: not-a-number\n");
                    } catch (Exception e) {
                        check(e.getClass().getSimpleName().contains("SchemaViolation"), "unexpected exception " + e);
                        note(firstLine(e.getMessage()));
                        return null;
                    }
                    throw new AssertionError("invalid YAML config was accepted");
                });
        test("YAML config with anchors, aliases and nested maps parses", "hazelcast",
                L("org.snakeyaml:snakeyaml-engine", "org.json:json", "com.github.erosb:everit-json-schema"), () -> {
                    Config c = new InMemoryYamlConfig(String.join("\n",
                            "hazelcast:",
                            "  cluster-name: " + cluster,
                            "  map:",
                            "    a: &defaults",
                            "      backup-count: 2",
                            "      time-to-live-seconds: 60",
                            "    b: *defaults",
                            ""));
                    check(c.getMapConfig("b").getBackupCount() == 2, "anchor/alias not resolved");
                    check(c.getMapConfig("a").getTimeToLiveSeconds() == 60, "nested value lost");
                    return null;
                });
        test("snakeyaml-engine API: load with anchors, dump round trip", "direct", L("org.snakeyaml:snakeyaml-engine"), () -> {
            Object ls = call(cls(S + "org.snakeyaml.engine.v2.api.LoadSettings"), "builder");
            Object load = nw(S + "org.snakeyaml.engine.v2.api.Load", call(ls, "build"));
            Map<?, ?> m = (Map<?, ?>) call(load, "loadFromString", "a: &x [1, 2]\nb: *x\nc: {d: true}\n");
            check(List.of(1, 2).equals(m.get("b")), "alias not resolved: " + m);
            Object ds = call(cls(S + "org.snakeyaml.engine.v2.api.DumpSettings"), "builder");
            Object dump = nw(S + "org.snakeyaml.engine.v2.api.Dump", call(ds, "build"));
            String out = (String) call(dump, "dumpToString", m);
            check(out.contains("d: true"), "unexpected dump " + out);
            return null;
        });
        test("org.json API: parse, navigate, serialise", "direct", L("org.json:json"), () -> {
            Object o = nw(S + "org.json.JSONObject", "{\"a\":[1,2],\"b\":{\"c\":\"x\"}}");
            check((int) call(call(o, "getJSONArray", "a"), "length") == 2, "array length");
            check("x".equals(call(call(o, "getJSONObject", "b"), "getString", "c")), "nested value");
            check(((String) call(o, "toString")).contains("\"c\":\"x\""), "toString");
            return null;
        });
        test("everit-json-schema API: valid document passes, invalid one is rejected", "direct",
                L("com.github.erosb:everit-json-schema", "org.json:json"), () -> {
                    Object raw = nw(S + "org.json.JSONObject",
                            "{\"type\":\"object\",\"properties\":{\"port\":{\"type\":\"integer\",\"minimum\":1}},\"required\":[\"port\"]}");
                    Object schema = call(cls(S + "org.everit.json.schema.loader.SchemaLoader"), "load", raw);
                    call(schema, "validate", nw(S + "org.json.JSONObject", "{\"port\":5701}"));
                    try {
                        call(schema, "validate", nw(S + "org.json.JSONObject", "{\"port\":0}"));
                    } catch (Throwable t) {
                        check(unwrap(t).getClass().getSimpleName().equals("ValidationException"), "unexpected " + unwrap(t));
                        return null;
                    }
                    throw new AssertionError("invalid document accepted");
                });
        test("XML member config parses (JDK DOM, control)", "hazelcast", L(CORE), () -> {
            Config c = new InMemoryXmlConfig("<hazelcast xmlns=\"http://www.hazelcast.com/schema/config\">"
                    + "<cluster-name>" + cluster + "</cluster-name></hazelcast>");
            check(cluster.equals(c.getClusterName()), "cluster name not read from XML");
            return null;
        });

        // ---------------- cluster: member (license decoding, classgraph), client ----------------
        String memberYaml = String.join("\n",
                "hazelcast:",
                "  cluster-name: " + cluster,
                "  license-key: " + license,
                "  jet:",
                "    enabled: true",
                "  integrity-checker:",
                "    enabled: true",
                "  network:",
                "    port:",
                "      port: " + port,
                "      auto-increment: true",
                "    join:",
                "      auto-detection:",
                "        enabled: false",
                "      multicast:",
                "        enabled: false",
                "      tcp-ip:",
                "        enabled: true",
                "        member-list:",
                "          - 127.0.0.1:" + port,
                "");
        member = test("member starts from YAML with the Enterprise license and the integrity checker on", "hazelcast",
                L(CORE, "org.snakeyaml:snakeyaml-engine", "io.github.classgraph:classgraph",
                        LIC + "com.fasterxml.jackson.core:jackson-databind", LIC + "com.fasterxml.jackson.core:jackson-core",
                        LIC + "com.fasterxml.jackson.core:jackson-annotations", LIC + "com.fasterxml.jackson.datatype:jackson-datatype-jsr310"),
                () -> {
                    Config cfg = new InMemoryYamlConfig(memberYaml);
                    cfg.setProperty("hazelcast.phone.home.enabled", "false");
                    HazelcastInstance m = Hazelcast.newHazelcastInstance(cfg);
                    check(m.getCluster().getMembers().size() == 1, "expected a single-member cluster");
                    note(String.valueOf(m.getCluster().getLocalMember().getAddress()));
                    return m;
                });
        String clientYaml = String.join("\n",
                "hazelcast-client:",
                "  cluster-name: " + cluster,
                "  network:",
                "    cluster-members:",
                "      - 127.0.0.1:" + port,
                "  connection-strategy:",
                "    connection-retry:",
                "      cluster-connect-timeout-millis: 20000",
                "");
        client = test("client connects using a YAML client config", "hazelcast", L(CORE, "org.snakeyaml:snakeyaml-engine"), () -> {
            if (member == null) {
                throw new Skip("member did not start");
            }
            ClientConfig cc = new YamlClientConfigBuilder(new ByteArrayInputStream(clientYaml.getBytes(StandardCharsets.UTF_8))).build();
            cc.setProperty("hazelcast.phone.home.enabled", "false");
            // the test classes live in the source launcher's in-memory class loader
            cc.setClassLoader(SmokeTest.class.getClassLoader());
            return HazelcastClient.newHazelcastClient(cc);
        });
        test("map put/get through the client", "hazelcast", L(CORE), () -> {
            needCluster();
            IMap<String, String> map = client.getMap("smoke");
            map.put("k", "v");
            check("v".equals(map.get("k")) && member.getMap("smoke").size() == 1, "entry not stored");
            return null;
        });
        test("Jet batch job runs on the member", "hazelcast", L(CORE), () -> {
            needCluster();
            // no lambdas from this class: the member could not load them. Use Hazelcast's own functions.
            Pipeline p = Pipeline.create();
            p.readFrom(TestSources.items(1, 2, 3, 4, 5)).writeTo(Sinks.map("jet-out", FunctionEx.identity(), FunctionEx.identity()));
            client.getJet().newJob(p).join();
            check(client.getMap("jet-out").size() == 5, "unexpected job output");
            return null;
        });

        // ---------------- license-shaded Jackson ----------------
        test("license-shaded Jackson API: ObjectMapper with JavaTimeModule round trip", "direct",
                L(LIC + "com.fasterxml.jackson.core:jackson-databind", LIC + "com.fasterxml.jackson.core:jackson-core",
                        LIC + "com.fasterxml.jackson.core:jackson-annotations", LIC + "com.fasterxml.jackson.datatype:jackson-datatype-jsr310"),
                () -> {
                    Object om = nw(LS + "com.fasterxml.jackson.databind.ObjectMapper");
                    call(om, "registerModule", nw(LS + "com.fasterxml.jackson.datatype.jsr310.JavaTimeModule"));
                    Instant t = (Instant) call(om, "readValue", "\"2026-12-16T10:00:00Z\"", Instant.class);
                    check(t.equals(Instant.parse("2026-12-16T10:00:00Z")), "instant " + t);
                    Map<?, ?> m = (Map<?, ?>) call(om, "readValue", "{\"a\":[1,{\"b\":null}],\"c\":1.5}", Map.class);
                    check(m.size() == 2, "map " + m);
                    String json = (String) call(om, "writeValueAsString", new TreeMap<>(Map.of("x", 1, "y", List.of("z"))));
                    check(json.equals("{\"x\":1,\"y\":[\"z\"]}"), "json " + json);
                    note("databind " + call(om, "version"));
                    return null;
                });

        // ---------------- jackson-core, jackson-jr ----------------
        test("HazelcastJsonValue predicate queries on the member (nested, arrays)", "hazelcast",
                L("com.fasterxml.jackson.core:jackson-core", "tools.jackson.core:jackson-core"), () -> {
                    needCluster();
                    IMap<Integer, HazelcastJsonValue> people = client.getMap("people");
                    for (int i = 0; i < 50; i++) {
                        people.put(i, new HazelcastJsonValue("{\"name\":\"p" + i + "\",\"age\":" + i
                                + ",\"address\":{\"city\":\"c" + (i % 5) + "\"},\"tags\":[\"t" + (i % 3) + "\",\"all\"]}"));
                    }
                    Collection<HazelcastJsonValue> over40 = people.values(Predicates.greaterThan("age", 40));
                    check(over40.size() == 9, "age > 40: " + over40.size());
                    check(people.values(Predicates.equal("address.city", "c2")).size() == 10, "nested attribute");
                    check(people.values(Predicates.equal("tags[any]", "t1")).size() == 17, "array [any]");
                    return null;
                });
        test("HazelcastJsonValue sorted index on a JSON attribute", "hazelcast", L("com.fasterxml.jackson.core:jackson-core", "tools.jackson.core:jackson-core"), () -> {
            needCluster();
            IMap<Integer, HazelcastJsonValue> people = client.getMap("people");
            people.addIndex(IndexType.SORTED, "age");
            check(people.values(Predicates.between("age", 10, 19)).size() == 10, "indexed range query");
            return null;
        });
        test("jackson-core API: streaming parser and generator", "direct", L("com.fasterxml.jackson.core:jackson-core"), () -> {
            Object f = nw(S + "com.fasterxml.jackson.core.JsonFactory");
            Object p = call(f, "createParser", "{\"a\":[1,2.5,\"x\",true,null],\"b\":{}}");
            int tokens = 0;
            while (call(p, "nextToken") != null) {
                tokens++;
            }
            check(tokens == 13, "tokens " + tokens);
            StringWriter w = new StringWriter();
            Object g = call(f, "createGenerator", w);
            call(g, "writeStartObject");
            call(g, "writeStringField", "k", "v");
            call(g, "writeEndObject");
            call(g, "close");
            check(w.toString().equals("{\"k\":\"v\"}"), "generated " + w);
            note("jackson-core " + call(f, "version"));
            return null;
        });
        test("jackson 3 core API: streaming parser and generator", "direct", L("tools.jackson.core:jackson-core"), () -> {
            Object f = nw(S + "tools.jackson.core.json.JsonFactory");
            Object rctx = call(cls(S + "tools.jackson.core.ObjectReadContext"), "empty");
            Object p = call(f, "createParser", rctx, "{\"a\":[1,2.5,\"x\",true,null],\"b\":{}}");
            int tokens = 0;
            while (call(p, "nextToken") != null) {
                tokens++;
            }
            check(tokens == 13, "tokens " + tokens);
            StringWriter w = new StringWriter();
            Object wctx = call(cls(S + "tools.jackson.core.ObjectWriteContext"), "empty");
            Object g = call(f, "createGenerator", wctx, w);
            call(g, "writeStartObject");
            call(g, "writeStringProperty", "k", "v");
            call(g, "writeEndObject");
            call(g, "close");
            check(w.toString().equals("{\"k\":\"v\"}"), "generated " + w);
            note("jackson-core " + call(f, "version"));
            return null;
        });
        test("jackson 3 databind API: JsonMapper round trip with java.time", "direct", L("tools.jackson.core:jackson-databind", "tools.jackson.core:jackson-core"), () -> {
            Object om = nw(S + "tools.jackson.databind.json.JsonMapper");
            Instant t = (Instant) call(om, "readValue", "\"2026-12-16T10:00:00Z\"", Instant.class);
            check(t.equals(Instant.parse("2026-12-16T10:00:00Z")), "instant " + t);
            String json = (String) call(om, "writeValueAsString", new TreeMap<>(Map.of("x", 1, "y", List.of("z"))));
            check(json.equals("{\"x\":1,\"y\":[\"z\"]}"), "json " + json);
            return null;
        });
        test("jackson 2 databind API (com.hazelcast.shaded): ObjectMapper round trip", "direct",
                L("com.fasterxml.jackson.core:jackson-databind", "com.fasterxml.jackson.core:jackson-core"), () -> {
                    Object om = nw(S + "com.fasterxml.jackson.databind.ObjectMapper");
                    Map<?, ?> m = (Map<?, ?>) call(om, "readValue", "{\"a\":[1,{\"b\":null}],\"c\":1.5}", Map.class);
                    check(m.size() == 2, "map " + m);
                    String json = (String) call(om, "writeValueAsString", new TreeMap<>(Map.of("x", 1, "y", List.of("z"))));
                    check(json.equals("{\"x\":1,\"y\":[\"z\"]}"), "json " + json);
                    return null;
                });
        test("JsonUtil: JSON to map, map to JSON", "hazelcast",
                L("com.fasterxml.jackson.jr:jackson-jr-objects", "com.fasterxml.jackson.core:jackson-core", "tools.jackson.jr:jackson-jr-objects", "tools.jackson.core:jackson-core"), () -> {
                    Map<String, Object> m = JsonUtil.mapFrom("{\"a\":1,\"b\":[true,\"x\"],\"c\":{\"d\":2.5}}");
                    check(((Number) m.get("a")).intValue() == 1, "a != 1");
                    check(((Number) ((Map<?, ?>) m.get("c")).get("d")).doubleValue() == 2.5, "nested map");
                    check(((List<?>) m.get("b")).size() == 2, "nested list");
                    // a plain map: in 5.7.x toJson rejects the jackson-jr 3 DeferredMap that mapFrom itself returns
                    Map<String, Object> plain = new LinkedHashMap<>();
                    plain.put("a", 1);
                    plain.put("c", new LinkedHashMap<>(Map.of("d", 2.5)));
                    plain.put("b", new ArrayList<>(List.of(true, "x")));
                    String json = JsonUtil.toJson(plain);
                    check(json.equals("{\"a\":1,\"c\":{\"d\":2.5},\"b\":[true,\"x\"]}"), "toJson " + json);
                    return null;
                });
        test("JsonUtil: JSON to beans and back", "hazelcast", L("com.fasterxml.jackson.jr:jackson-jr-objects", "tools.jackson.jr:jackson-jr-objects"), () -> {
            Person p = JsonUtil.beanFrom("{\"name\":\"Ann\",\"age\":42}", Person.class);
            check("Ann".equals(p.name) && p.age == 42, "bean " + p.name + "/" + p.age);
            check(JsonUtil.toJson(p).contains("\"age\":42"), "bean to JSON");
            List<Person> list = JsonUtil.listFrom("[{\"name\":\"a\"},{\"name\":\"b\"}]", Person.class);
            check(list.size() == 2 && "b".equals(list.get(1).name), "list of beans");
            return null;
        });
        test("JsonUtil honours @JsonProperty on user classes", "hazelcast",
                L("com.fasterxml.jackson.jr:jackson-jr-annotation-support", "tools.jackson.jr:jackson-jr-annotation-support"), () -> {
                    Renamed r = JsonUtil.beanFrom("{\"full_name\":\"Ann\"}", Renamed.class);
                    check("Ann".equals(r.name), "@JsonProperty not applied on read");
                    check(JsonUtil.toJson(r).contains("\"full_name\""), "@JsonProperty not applied on write");
                    return null;
                });

        // ---------------- woodstox, stax2 ----------------
        test("woodstox API: StAX read (stax2 reader) and write", "direct",
                L("com.fasterxml.woodstox:woodstox-core", "org.codehaus.woodstox:stax2-api"), () -> {
                    Object inf = nw(S + "com.ctc.wstx.stax.WstxInputFactory");
                    Object r = call(inf, "createXMLStreamReader", new StringReader("<a x=\"1\"><b>t</b><b/></a>"));
                    check(cls(S + "org.codehaus.stax2.XMLStreamReader2").isInstance(r), "not a stax2 reader");
                    int elements = 0;
                    while ((boolean) call(r, "hasNext")) {
                        if ((int) call(r, "next") == 1) {
                            elements++;
                        }
                    }
                    check(elements == 3, "elements " + elements);
                    Object outf = nw(S + "com.ctc.wstx.stax.WstxOutputFactory");
                    StringWriter sw = new StringWriter();
                    Object w = call(outf, "createXMLStreamWriter", sw);
                    call(w, "writeStartElement", "a");
                    call(w, "writeCharacters", "x<y");
                    call(w, "writeEndElement");
                    call(w, "close");
                    check(sw.toString().equals("<a>x&lt;y</a>"), "written " + sw);
                    return null;
                });
        test("woodstox does not become the JVM-wide StAX provider", "hazelcast", L("com.fasterxml.woodstox:woodstox-core"), () -> {
            String impl = javax.xml.stream.XMLInputFactory.newInstance().getClass().getName();
            check(!impl.contains("wstx"), "JDK XMLInputFactory is now " + impl);
            note(impl);
            return null;
        });

        // ---------------- classgraph ----------------
        test("classgraph API: scan a Hazelcast package", "direct", L("io.github.classgraph:classgraph"), () -> {
            Object cg = nw(S + "io.github.classgraph.ClassGraph");
            call(cg, "acceptPackages", (Object) new String[]{"com.hazelcast.map"});
            Object sr = call(cg, "scan");
            try {
                int n = (int) call(call(sr, "getAllClasses"), "size");
                check(n >= 10, "classes found " + n);
                note(n + " classes");
            } finally {
                call(sr, "close");
            }
            return null;
        });

        // ---------------- HikariCP ----------------
        test("HikariCP API: pool configuration validates", "direct", L("com.zaxxer:HikariCP"), () -> {
            Object hc = nw(S + "com.zaxxer.hikari.HikariConfig");
            call(hc, "setJdbcUrl", "jdbc:smoke://localhost/db");
            call(hc, "setMaximumPoolSize", 3);
            call(hc, "setPoolName", "smoke");
            call(hc, "validate");
            check((int) call(hc, "getMaximumPoolSize") == 3, "pool size");
            return null;
        });

        // ---------------- jctools, agrona ----------------
        test("jctools API: MPSC queue and non-blocking map", "direct", L("org.jctools:jctools-core"), () -> {
            Object q = nw(S + "org.jctools.queues.MpscArrayQueue", 16);
            for (int i = 0; i < 16; i++) {
                check((boolean) call(q, "offer", i), "offer " + i);
            }
            check(!(boolean) call(q, "offer", 99), "queue should be full");
            check(Integer.valueOf(0).equals(call(q, "poll")), "FIFO order");
            try {
                Object m = nw(S + "org.jctools.maps.NonBlockingHashMap");
                call(m, "put", "a", 1);
                check(Integer.valueOf(1).equals(call(m, "get", "a")), "map get");
            } catch (ClassNotFoundException e) {
                note("jctools maps not bundled (filtered out before 5.5): queue only");
            }
            return null;
        });
        test("agrona API: primitive map and expandable buffer", "direct", L("org.agrona:agrona"), () -> {
            Object m = nw(S + "org.agrona.collections.Int2ObjectHashMap");
            call(m, "put", 7, "seven");
            check("seven".equals(call(m, "get", 7)), "Int2ObjectHashMap");
            Object b = nw(S + "org.agrona.ExpandableArrayBuffer", 8);
            call(b, "putLong", 100, 42L);
            check((long) call(b, "getLong", 100) == 42L, "buffer did not expand");
            return null;
        });

        // ---------------- objenesis ----------------
        test("compact serialization of a class without a no-arg constructor", "hazelcast", L("org.objenesis:objenesis"), () -> {
            needCluster();
            IMap<Integer, NoDefaultCtor> map = client.getMap("compact");
            map.put(1, new NoDefaultCtor(5, "five"));
            NoDefaultCtor back = map.get(1);
            check(back.x == 5 && "five".equals(back.s), "fields lost");
            return null;
        });
        test("objenesis API: instantiate without calling a constructor", "direct", L("org.objenesis:objenesis"), () -> {
            Object o = call(nw(S + "org.objenesis.ObjenesisStd"), "newInstance", NoDefaultCtor.class);
            check(o instanceof NoDefaultCtor && ((NoDefaultCtor) o).x == 0, "instance " + o);
            return null;
        });

        // ---------------- jvector, commons-numbers, commons-statistics ----------------
        test("vector collection: put documents and search nearest neighbours", "hazelcast",
                L("io.github.jbellis:jvector-base", "org.apache.commons:commons-statistics-distribution"), () -> {
                    needCluster();
                    // through reflection: vector collections exist only from 5.5, and the test must compile on older jars
                    String V = "com.hazelcast.vector.";
                    String VC = "com.hazelcast.config.vector.";
                    Class<?> vcClass;
                    try {
                        vcClass = cls(V + "VectorCollection");
                    } catch (ClassNotFoundException e) {
                        throw new Skip("no vector collections in this Hazelcast version");
                    }
                    Object idx = nw(VC + "VectorIndexConfig");
                    call(idx, "setMetric", Enum.valueOf(cls(VC + "Metric").asSubclass(Enum.class), "EUCLIDEAN"));
                    call(idx, "setDimension", 3);
                    Object vcc = nw(VC + "VectorCollectionConfig", "vectors");
                    call(vcc, "addVectorIndexConfig", idx);
                    Object vc = call(vcClass, "getCollection", client, vcc);
                    Class<?> values = cls(V + "VectorValues");
                    for (int i = 1; i <= 20; i++) {
                        Object doc = call(cls(V + "VectorDocument"), "of", "doc" + i, call(values, "of", (Object) new float[]{i, 1f, 0.5f}));
                        join(call(vc, "putAsync", i, doc));
                    }
                    join(call(vc, "optimizeAsync"));
                    Object opts = call(cls(V + "SearchOptions"), "of", 3, true, false);
                    Object res = join(call(vc, "searchAsync", call(values, "of", (Object) new float[]{20f, 1f, 0.5f}), opts));
                    int n = (int) call(res, "size");
                    check(n == 3, "results " + n);
                    Object top = call(call(call(res, "results"), "next"), "getKey");
                    check(Integer.valueOf(20).equals(top), "nearest neighbour was " + top);
                    return null;
                });
        test("jvector API: vector dot product", "direct", L("io.github.jbellis:jvector-base"), () -> {
            Class<?> util = cls(S + "io.github.jbellis.jvector.vector.VectorUtil");
            Object a = new float[]{1f, 2f, 3f};
            Object b = new float[]{4f, 5f, 6f};
            Object provider = call(cls(S + "io.github.jbellis.jvector.vector.VectorizationProvider"), "getInstance");
            if (hasMethod(provider.getClass(), "getVectorTypeSupport")) {      // jvector 3.x: vectors are objects
                Object vts = call(provider, "getVectorTypeSupport");
                a = call(vts, "createFloatVector", a);
                b = call(vts, "createFloatVector", b);
            }
            float dot = (float) call(util, "dotProduct", a, b);
            check(Math.abs(dot - 32f) < 1e-4, "dot " + dot);
            return null;
        });
        test("commons-statistics API: binomial distribution as used by vector search", "direct",
                L("org.apache.commons:commons-statistics-distribution"), () -> {
                    // Exactly the calls Hazelcast's PartitionLimitEstimatingSearcher makes, through method handles
                    // and not getMethods(): the vendor jar bundles commons-statistics without commons-rng, so
                    // reflecting over all methods of the distribution class fails on the sampler signatures.
                    var lookup = java.lang.invoke.MethodHandles.publicLookup();
                    Class<?> bdc = cls(S + "org.apache.commons.statistics.distribution.BinomialDistribution");
                    Object bd = inv(lookup.findStatic(bdc, "of", java.lang.invoke.MethodType.methodType(bdc, int.class, double.class)),
                            10, 0.5d);
                    int isp = (int) inv(lookup.findVirtual(bdc, "inverseSurvivalProbability",
                            java.lang.invoke.MethodType.methodType(int.class, double.class)), bd, 0.5d);
                    check(isp == 5, "binomial inverse survival " + isp);
                    return null;
                });
        test("commons-numbers API: gamma function and regularized gamma (continued fraction)", "direct",
                L("org.apache.commons:commons-numbers-gamma", "org.apache.commons:commons-numbers-fraction"), () -> {
                    double g = (double) call(cls(S + "org.apache.commons.numbers.gamma.Gamma"), "value", 5d);
                    check(Math.abs(g - 24d) < 1e-9, "gamma(5) " + g);
                    // Q(1, x) = e^-x, evaluated with the continued fraction of commons-numbers-fraction
                    double q = (double) call(cls(S + "org.apache.commons.numbers.gamma.RegularizedGamma$Q"), "value", 1d, 3d);
                    check(Math.abs(q - Math.exp(-3)) < 1e-12, "Q(1,3) " + q);
                    return null;
                });

        test("client and member shut down cleanly", "hazelcast", L(CORE), () -> {
            if (client != null) {
                client.shutdown();
            }
            if (member != null) {
                member.shutdown();
            }
            return null;
        });

        int failed = report(jar, bi);
        Hazelcast.shutdownAll();
        HazelcastClient.shutdownAll();
        System.exit(failed == 0 ? 0 : 1);
    }

    // ---------------------------------------------------------------------------------------------
    // Report
    // ---------------------------------------------------------------------------------------------

    static int report(URL jar, BuildInfo bi) throws Exception {
        Map<String, String> expected = new LinkedHashMap<>();
        List<String> unmatched = new ArrayList<>();
        Set<String> bundledKeys = new LinkedHashSet<>();
        LIBS.stream().filter(l -> packagePresent(l.pkg)).forEach(l -> bundledKeys.add(l.key));
        String exp = System.getenv("SMOKE_EXPECT");
        if (exp != null) {
            // g:a:v applies to every copy of the library; g:a:v@prefix to the copy under that relocation prefix
            for (String gav : exp.split(",")) {
                String[] at = gav.trim().split("@");
                String[] p = at[0].split(":");
                if (p.length != 3) {
                    unmatched.add(gav);
                    continue;
                }
                String ga = p[0] + ":" + p[1];
                String prefix = at.length > 1 ? at[1] : "";
                boolean found = false;
                if ((prefix.isEmpty() || S.equals(prefix + ".")) && bundledKeys.contains(ga)) {
                    expected.put(ga, p[2]);
                    found = true;
                }
                if ((prefix.isEmpty() || LS.equals(prefix + ".")) && bundledKeys.contains(LIC + ga)) {
                    expected.put(LIC + ga, p[2]);
                    found = true;
                }
                if (!found) {
                    unmatched.add(gav);
                }
            }
        }
        List<Map<String, Object>> libRows = new ArrayList<>();
        int libFailures = 0;
        for (Lib lib : LIBS) {
            List<Result> rs = RESULTS.stream().filter(r -> r.libs.contains(lib.key)).toList();
            long pass = rs.stream().filter(r -> r.status == Status.PASS).count();
            long fail = rs.stream().filter(r -> r.status == Status.FAIL).count();
            long skip = rs.stream().filter(r -> r.status == Status.SKIP).count();
            boolean license = lib.key.startsWith(LIC);
            boolean sharedMetadata = license && lib.ga.endsWith(":jackson-core");
            Set<String> metadata = lib.key.equals(CORE) ? Set.of(bi.getVersion()) : versionsInJar(lib.ga);
            String meta = metadata.isEmpty() ? "-" : String.join("/", metadata);
            if (sharedMetadata) {
                meta += " (shared with the main copy)";
            }
            String verified = VERIFIED.getProperty(lib.key);
            String version = lib.key.equals(CORE) ? bi.getVersion()
                    : verified != null ? verified : (sharedMetadata || metadata.isEmpty() ? "?" : meta + " (metadata)");
            // a version is confirmed if either the verified version or (when there is no verified one) the metadata matches
            Set<String> versions = new LinkedHashSet<>();
            if (verified != null) {
                versions.add(verified.split(" ")[0]);
            } else if (!sharedMetadata) {
                versions.addAll(metadata);
            }
            String expect = expected.get(lib.key);
            String status;
            if (!packagePresent(lib.pkg)) {
                status = "NOT BUNDLED";
            } else if (fail > 0) {
                status = "FAIL";
            } else if (expect != null && !versions.contains(expect)) {
                status = "FAIL (version)";
            } else if (pass == 0) {
                status = "NOT TESTED";
            } else {
                status = "PASS";
            }
            if (status.startsWith("FAIL")) {
                libFailures++;
            }
            Map<String, Object> row = new LinkedHashMap<>();
            row.put("library", lib.key);
            row.put("version", version);
            row.put("metadata", meta);
            row.put("expected", expect == null ? "" : expect);
            row.put("usedFor", lib.usedFor);
            row.put("tests", pass + "/" + rs.size() + (skip > 0 ? " (" + skip + " skipped)" : ""));
            row.put("status", status);
            libRows.add(row);
        }
        long passed = RESULTS.stream().filter(r -> r.status == Status.PASS).count();
        long skipped = RESULTS.stream().filter(r -> r.status == Status.SKIP).count();
        long testFailures = RESULTS.stream().filter(r -> r.status == Status.FAIL).count();
        int failed = (int) Math.max(testFailures, libFailures) + unmatched.size();

        StringBuilder md = new StringBuilder();
        md.append("# Smoke test report\n\n");
        md.append("- Jar: `").append(jar).append("`\n");
        md.append("- Hazelcast: ").append(bi.getVersion()).append(" (build ").append(bi.getBuild()).append(")\n");
        md.append("- jackson-annotations on the classpath (the application's): ").append(annotationsVersion()).append('\n');
        md.append("- Java: ").append(System.getProperty("java.vendor")).append(' ').append(System.getProperty("java.version")).append('\n');
        md.append("- Result: **").append(failed == 0 ? "PASS" : "FAIL").append("** (").append(passed).append(" of ")
          .append(RESULTS.size()).append(" tests passed, ").append(skipped).append(" skipped)\n\n");
        if (!unmatched.isEmpty()) {
            md.append("**Expected but not found in this jar:** ").append(String.join(", ", unmatched)).append("\n\n");
        }
        md.append("## Libraries\n\n");
        md.append("Version in jar: what the dependency listing found in the classes (verified against the declared version, "
                + "or identified by API fingerprint). Metadata: what META-INF/maven/**/pom.properties says.\n\n");
        md.append("| Library | Version in jar | Metadata | Expected | Used by Hazelcast for | Tests passed | Result |\n|---|---|---|---|---|---|---|\n");
        for (Map<String, Object> r : libRows) {
            md.append("| ").append(r.get("library")).append(" | ").append(r.get("version")).append(" | ").append(r.get("metadata"))
              .append(" | ").append(r.get("expected"))
              .append(" | ").append(r.get("usedFor")).append(" | ").append(r.get("tests")).append(" | ").append(r.get("status")).append(" |\n");
        }
        md.append("\n## Tests\n\n| Result | Test | Kind | Libraries | ms | Detail |\n|---|---|---|---|---|---|\n");
        for (Result r : RESULTS) {
            md.append("| ").append(r.status).append(" | ").append(r.name).append(" | ").append(r.kind).append(" | ")
              .append(String.join(", ", shortNames(r.libs))).append(" | ").append(r.millis).append(" | ")
              .append(r.detail.replace("|", "\\|").replace("\n", " ")).append(" |\n");
        }

        System.out.println();
        String line = "=".repeat(118);
        System.out.println(line);
        System.out.printf("%-62s %-28s %-10s %-7s %s%n", "LIBRARY", "VERSION IN JAR", "EXPECTED", "TESTS", "RESULT");
        System.out.println(line);
        List<String> notBundled = new ArrayList<>();
        for (Map<String, Object> r : libRows) {
            if ("NOT BUNDLED".equals(r.get("status"))) {
                notBundled.add((String) r.get("library"));
                continue;
            }
            System.out.printf("%-62s %-28s %-10s %-7s %s%n", r.get("library"), trunc((String) r.get("version"), 28),
                    r.get("expected"), ((String) r.get("tests")).split(" ")[0], r.get("status"));
        }
        System.out.println(line);
        if (!notBundled.isEmpty()) {
            System.out.println("Not in this jar (tests skipped): " + String.join(", ", notBundled));
        }
        for (String gav : unmatched) {
            System.out.println("FAIL: expected " + gav + ", but this test found no such library in the jar");
        }
        for (Result r : RESULTS) {
            if (r.status == Status.FAIL) {
                System.out.println(r.status + ": " + r.name + "  -> " + r.detail);
            }
        }
        System.out.println((failed == 0 ? "SMOKE TEST PASSED" : "SMOKE TEST FAILED") + " (" + passed + " of " + RESULTS.size()
                + " tests passed, " + skipped + " skipped)");

        String reportPath = System.getProperty("smoke.report");
        if (reportPath != null) {
            Path p = Path.of(reportPath).toAbsolutePath();
            Files.createDirectories(p.getParent());
            Files.writeString(p, md.toString());
            Files.writeString(Path.of(p.toString().replaceAll("\\.md$", "") + ".json"), toJson(libRows));
            System.out.println("Report: " + p);
        }
        return failed;
    }

    static String toJson(List<Map<String, Object>> libRows) {
        StringBuilder sb = new StringBuilder("{\n  \"libraries\": [\n");
        for (int i = 0; i < libRows.size(); i++) {
            sb.append("    ").append(obj(libRows.get(i))).append(i < libRows.size() - 1 ? ",\n" : "\n");
        }
        sb.append("  ],\n  \"tests\": [\n");
        for (int i = 0; i < RESULTS.size(); i++) {
            Result r = RESULTS.get(i);
            Map<String, Object> m = new LinkedHashMap<>();
            m.put("name", r.name);
            m.put("kind", r.kind);
            m.put("libraries", String.join(",", r.libs));
            m.put("status", r.status.toString());
            m.put("millis", String.valueOf(r.millis));
            m.put("detail", r.detail);
            sb.append("    ").append(obj(m)).append(i < RESULTS.size() - 1 ? ",\n" : "\n");
        }
        return sb.append("  ]\n}\n").toString();
    }

    static String obj(Map<String, Object> m) {
        StringBuilder sb = new StringBuilder("{");
        m.forEach((k, v) -> sb.append(sb.length() > 1 ? ", " : "").append('"').append(k).append("\": \"")
                .append(String.valueOf(v).replace("\\", "\\\\").replace("\"", "\\\"").replace("\n", " ")).append('"'));
        return sb.append('}').toString();
    }

    /** Versions recorded in META-INF/maven/g/a/pom.properties of the jar under test. */
    static Set<String> versionsInJar(String ga) throws Exception {
        String[] p = ga.split(":");
        Set<String> out = new LinkedHashSet<>();
        String jar = Hazelcast.class.getProtectionDomain().getCodeSource().getLocation().toString();
        Enumeration<URL> urls = SmokeTest.class.getClassLoader().getResources("META-INF/maven/" + p[0] + "/" + p[1] + "/pom.properties");
        while (urls.hasMoreElements()) {
            URL u = urls.nextElement();
            if (!u.toString().contains(jar)) {
                continue;
            }
            Properties props = new Properties();
            try (var in = u.openStream()) {
                props.load(in);
            }
            out.add(props.getProperty("version"));
        }
        return out;
    }

    static String annotationsVersion() {
        try {
            URL u = cls("com.fasterxml.jackson.annotation.JsonProperty").getProtectionDomain().getCodeSource().getLocation();
            String f = u.getPath();
            return f.substring(f.lastIndexOf('/') + 1);
        } catch (Exception e) {
            return "none";
        }
    }

    static boolean bundled(String key) {
        return LIBS.stream().filter(l -> l.key.equals(key)).findFirst().map(l -> packagePresent(l.pkg)).orElse(true);
    }

    static boolean packagePresent(String pkg) {
        String path = pkg.replace('.', '/') + "/";
        return SmokeTest.class.getClassLoader().getResource(path) != null;
    }

    static List<String> shortNames(List<String> libs) {
        return libs.stream().map(k -> (k.startsWith(LIC) ? "license:" : "") + k.substring(k.lastIndexOf(':') + 1)).toList();
    }

    static String trunc(String s, int n) {
        return s.length() <= n ? s : s.substring(0, n - 3) + "...";
    }

    // ---------------------------------------------------------------------------------------------
    // Reflection helpers for the relocated library APIs
    // ---------------------------------------------------------------------------------------------

    static Class<?> cls(String name) throws ClassNotFoundException {
        return Class.forName(name, true, SmokeTest.class.getClassLoader());
    }

    static Object nw(String className, Object... args) throws Exception {
        Constructor<?> best = null;
        for (Constructor<?> c : cls(className).getConstructors()) {
            if (fits(c, args) && (best == null || specificity(c, args) > specificity(best, args))) {
                best = c;
            }
        }
        if (best == null) {
            throw new NoSuchMethodException(className + ".<init> taking " + args.length + " args");
        }
        return best.newInstance(args);
    }

    /** Overload resolution, roughly: parameters equal to the argument's class beat broader ones (String over Object). */
    static int specificity(Executable e, Object[] args) {
        int score = 0;
        Class<?>[] ps = e.getParameterTypes();
        for (int i = 0; i < ps.length; i++) {
            if (args[i] != null && (ps[i] == args[i].getClass() || ps[i].isPrimitive())) {
                score += 2;
            } else if (args[i] != null && ps[i] != Object.class) {
                score += 1;
            }
        }
        return score;
    }

    /** Invoke a public method (static when target is a Class) whose parameters accept the arguments. */
    static Object call(Object target, String name, Object... args) throws Exception {
        boolean isStatic = target instanceof Class<?>;
        Class<?> type = isStatic ? (Class<?>) target : target.getClass();
        Method best = null;
        for (Method m : type.getMethods()) {
            if (m.getName().equals(name) && Modifier.isStatic(m.getModifiers()) == isStatic && fits(m, args)
                    && (best == null || specificity(m, args) > specificity(best, args))) {
                best = m;
            }
        }
        if (best == null) {
            throw new NoSuchMethodException(type.getName() + "." + name + " taking " + args.length + " args");
        }
        return publicDeclaration(type, best).invoke(isStatic ? null : target, args);
    }

    /** The same method declared on a public type, so that it can be invoked on a non-public implementation. */
    static Method publicDeclaration(Class<?> type, Method m) {
        if (Modifier.isPublic(m.getDeclaringClass().getModifiers())) {
            return m;
        }
        for (Class<?> k : supertypes(type)) {
            if (Modifier.isPublic(k.getModifiers())) {
                try {
                    return k.getMethod(m.getName(), m.getParameterTypes());
                } catch (NoSuchMethodException ignored) {
                    // keep looking
                }
            }
        }
        m.trySetAccessible();
        return m;
    }

    static List<Class<?>> supertypes(Class<?> t) {
        List<Class<?>> out = new ArrayList<>();
        for (Class<?> k = t; k != null; k = k.getSuperclass()) {
            out.add(k);
            for (Class<?> i : k.getInterfaces()) {
                out.addAll(supertypes(i));
            }
        }
        return out;
    }

    static boolean fits(Executable e, Object[] args) {
        Class<?>[] ps = e.getParameterTypes();
        if (ps.length != args.length) {
            return false;
        }
        for (int i = 0; i < ps.length; i++) {
            Class<?> p = ps[i];
            Object a = args[i];
            if (a == null) {
                if (p.isPrimitive()) {
                    return false;
                }
            } else if (p.isPrimitive()) {
                boolean ok = p == int.class && a instanceof Integer || p == long.class && a instanceof Long
                        || p == double.class && a instanceof Double || p == float.class && a instanceof Float
                        || p == boolean.class && a instanceof Boolean;
                if (!ok) {
                    return false;
                }
            } else if (!p.isInstance(a)) {
                return false;
            }
        }
        return true;
    }

    static Object inv(java.lang.invoke.MethodHandle h, Object... args) throws Exception {
        try {
            return h.invokeWithArguments(args);
        } catch (Exception | Error e) {
            throw e;
        } catch (Throwable t) {
            throw new RuntimeException(t);
        }
    }

    static boolean hasMethod(Class<?> type, String name) {
        for (Method m : type.getMethods()) {
            if (m.getName().equals(name)) {
                return true;
            }
        }
        return false;
    }

    /** CompletionStage -> its value. */
    static Object join(Object stage) throws Exception {
        return call(call(stage, "toCompletableFuture"), "join");
    }

    static Throwable unwrap(Throwable t) {
        while (t instanceof InvocationTargetException && t.getCause() != null) {
            t = t.getCause();
        }
        return t;
    }

    static String firstNonEmpty(String a, String b) {
        if (a != null && !a.isBlank()) {
            return a.trim();
        }
        return b != null && !b.isBlank() ? b.trim() : null;
    }

    static String firstLine(String s) {
        return s == null ? "" : s.lines().findFirst().orElse("");
    }

    // ---------------------------------------------------------------------------------------------
    // Types used by the tests
    // ---------------------------------------------------------------------------------------------

    public static class Person {
        public String name;
        public int age;
    }

    public static class Renamed {
        @JsonProperty("full_name")
        public String name;
    }

    /** No no-arg constructor: compact serialization has to instantiate it through Objenesis. */
    public static class NoDefaultCtor {
        public int x;
        public String s;

        public NoDefaultCtor(int x, String s) {
            this.x = x;
            this.s = s;
        }
    }
}

import com.hazelcast.client.HazelcastClient;
import com.hazelcast.client.config.YamlClientConfigBuilder;
import com.hazelcast.com.fasterxml.jackson.core.JsonFactory;
import com.hazelcast.com.fasterxml.jackson.core.JsonToken;
import com.hazelcast.com.fasterxml.jackson.core.async.ByteArrayFeeder;
import com.hazelcast.jet.json.JsonUtil;
import com.hazelcast.org.everit.json.schema.loader.SchemaLoader;
import com.hazelcast.org.json.JSONObject;

import java.io.ByteArrayInputStream;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.util.Collections;
import java.util.Properties;

public class Client {
    private static void require(boolean condition, String label) {
        if (!condition) throw new AssertionError(label);
        System.out.println("PASS " + label);
    }

    public static void main(String[] args) throws Exception {
        JsonFactory factory = new JsonFactory();
        require("2.18.12".equals(factory.version().toString()), "Jackson runtime version");
        Properties jsonMetadata = new Properties();
        try (InputStream input = JSONObject.class.getResourceAsStream("/META-INF/maven/org.json/json/pom.properties")) {
            jsonMetadata.load(input);
        }
        require("20260719".equals(jsonMetadata.getProperty("version")), "org.json version");
        JSONObject json = new JSONObject("{\"count\":7}");
        require(json.getInt("count") == 7, "org.json parse");
        SchemaLoader.load(new JSONObject("{\"type\":\"object\",\"required\":[\"count\"]}")).validate(json);
        System.out.println("PASS Everit schema validation");
        require(((Number) JsonUtil.mapFrom(JsonUtil.toJson(Collections.singletonMap("count", 7))).get("count")).intValue() == 7,
                "Hazelcast Jet JSON round trip");

        byte[] bytes = "[7,12.5]".getBytes(StandardCharsets.UTF_8);
        try (com.hazelcast.com.fasterxml.jackson.core.JsonParser parser = factory.createNonBlockingByteArrayParser()) {
            ByteArrayFeeder feeder = (ByteArrayFeeder) parser.getNonBlockingInputFeeder();
            feeder.feedInput(bytes, 0, bytes.length);
            feeder.endOfInput();
            require(parser.nextToken() == JsonToken.START_ARRAY
                    && parser.nextToken() == JsonToken.VALUE_NUMBER_INT && parser.getIntValue() == 7
                    && parser.nextToken() == JsonToken.VALUE_NUMBER_FLOAT && parser.getDoubleValue() == 12.5
                    && parser.nextToken() == JsonToken.END_ARRAY && parser.nextToken() == null,
                    "Jackson async parser");
        }

        String yaml = "hazelcast-client:\n"
                + "  cluster-name: security-patch-525\n"
                + "  network:\n"
                + "    cluster-members: [127.0.0.1:15726]\n";
        com.hazelcast.client.config.ClientConfig config = new YamlClientConfigBuilder(
                new ByteArrayInputStream(yaml.getBytes(StandardCharsets.UTF_8))).build();
        config.setProperty("hazelcast.logging.type", "none");
        config.getConnectionStrategyConfig().getConnectionRetryConfig().setClusterConnectTimeoutMillis(5000);
        com.hazelcast.core.HazelcastInstance client = HazelcastClient.newHazelcastClient(config);
        try {
            com.hazelcast.map.IMap<String, String> map = client.<String, String>getMap("security-patch-smoke");
            map.put("ping", "pong");
            require("pong".equals(map.get("ping")), "YAML client and IMap round trip");
        } finally {
            client.shutdown();
        }
    }
}

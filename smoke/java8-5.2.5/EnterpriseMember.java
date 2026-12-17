import com.hazelcast.config.Config;
import com.hazelcast.core.Hazelcast;
public class EnterpriseMember {
    public static void main(String[] args) {
        Config config = new Config();
        config.setLicenseKey(System.getenv("HZ_LICENSEKEY"));
        config.setClusterName("security-patch-525");
        config.setProperty("hazelcast.logging.type", "none");
        config.getNetworkConfig().getInterfaces().setEnabled(true).addInterface("127.0.0.1");
        config.getJetConfig().setEnabled(false);
        config.getNetworkConfig().setPort(15726).setPortAutoIncrement(false).getJoin()
              .getMulticastConfig().setEnabled(false);
        Hazelcast.newHazelcastInstance(config);
        System.out.println("MEMBER_READY");
    }
}

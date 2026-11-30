import com.flowgate.control.messaging.RabbitDelivery;
import com.flowgate.control.portal.PortalStore;
import com.flowgate.control.promotion.PromotionIntentRabbitConfiguration;
import com.flowgate.control.promotion.PromotionService;
import java.util.Map;
import org.springframework.amqp.rabbit.connection.CachingConnectionFactory;
import org.springframework.amqp.rabbit.core.RabbitTemplate;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DataSourceTransactionManager;
import org.springframework.jdbc.datasource.DriverManagerDataSource;

/** 仅由随机 owner 冒烟脚本启动，在真实 Service 领取及实际 Confirm 边界退出。 */
class V12E2PromotionLeaseProbe {
    public static void main(String[] args) throws Exception {
        var env = System.getenv();
        var source = new DriverManagerDataSource(env.get("FG_MYSQL_URL"), env.get("FG_MYSQL_USERNAME"),
                env.get("FG_MYSQL_PASSWORD"));
        var store = new PortalStore(new JdbcTemplate(source));
        var promotions = new PromotionService(store,null,null,null,null,null,null,null,
                new DataSourceTransactionManager(source));
        if (args[0].equals("late")) {
            Map<String,Object> old = Map.of("id",Long.parseLong(args[1]),"lease_owner",args[2]);
            promotions.published(old);
            promotions.failed(old,false);
            return;
        }
        var rows = promotions.claimOutbox();
        if (rows.size()!=1 || PortalStore.n(rows.get(0),"id")!=Long.parseLong(args[1])) {
            throw new AssertionError("PROBE_EXPECTED_ONE_TARGET");
        }
        var row = rows.get(0);
        if (args[0].equals("confirm")) {
            var connection = new CachingConnectionFactory(env.get("FLOWGATE_RABBITMQ_HOST"),
                    Integer.parseInt(env.get("FLOWGATE_RABBITMQ_PORT")));
            connection.setUsername(env.get("FLOWGATE_RABBITMQ_USERNAME"));
            connection.setPassword(env.get("FLOWGATE_RABBITMQ_PASSWORD"));
            connection.setVirtualHost("/flowgate-v12");
            connection.setPublisherConfirmType(CachingConnectionFactory.ConfirmType.CORRELATED);
            connection.setPublisherReturns(true);
            var template = new RabbitTemplate(connection);
            template.setMandatory(true);
            RabbitDelivery.confirmed(template,PromotionIntentRabbitConfiguration.EXCHANGE,
                    "promo-intent",PortalStore.s(row,"payload_json"),PortalStore.s(row,"event_id"),0);
            System.out.println("CONFIRM_BEFORE_WRITEBACK");
        } else {
            System.out.println("LEASE_BEFORE_PUBLISH");
        }
        System.out.flush();
        Runtime.getRuntime().halt(27);
    }
}

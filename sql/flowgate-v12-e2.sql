-- 先安装 V12-A，再在授权维护窗口执行。索引可重复安装，无数据改写。
SET @e2_usage_day = IF(EXISTS(
  SELECT 1 FROM information_schema.statistics
   WHERE table_schema=DATABASE() AND table_name='fg_api_usage_outbox' AND index_name='ix_e2_usage_event_day'
), 'SELECT 1', 'ALTER TABLE fg_api_usage_outbox ADD INDEX ix_e2_usage_event_day ((CAST(LEFT(JSON_UNQUOTE(JSON_EXTRACT(payload_json,''$.eventTime'')),10) AS CHAR(10) CHARACTER SET ascii)), id)');
PREPARE e2_index FROM @e2_usage_day;
EXECUTE e2_index;
DEALLOCATE PREPARE e2_index;

-- 按活动和 Intent ID 稳定续页，避免每页重排同一活动的历史记录。
SET @e2_promo_scan = IF(EXISTS(
  SELECT 1 FROM information_schema.statistics
   WHERE table_schema=DATABASE() AND table_name='fg_promo_purchase_intent' AND index_name='ix_e2_promo_intent_page'
), 'SELECT 1', 'ALTER TABLE fg_promo_purchase_intent ADD INDEX ix_e2_promo_intent_page (promotion_id,id)');
PREPARE e2_index FROM @e2_promo_scan;
EXECUTE e2_index;
DEALLOCATE PREPARE e2_index;

#!/usr/bin/env python3
"""Prepare isolated source data for the 101st app, entitlement and listing selectors."""
import argparse
import secrets
from v12_d_lab import Lab, c

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--owner',required=True)
args = parser.parse_args()
lab = Lab()
if args.owner!=lab.state['owner'] or lab.state['project']!='flowgate-v11-demo-'+args.owner[:12]:
    raise SystemExit('指定 owner 不属于此隔离候选')
lab.container('mysql')
token=lab.portal()
developer=lab.request('/portal/api/my-developers',token)[0]['id']
app=lab.app(token,'E2 workbench entitlements')['id']
spice=secrets.token_hex(4)

# 1. 真实外键，按单个工作区生成分页测试数据，账户与应用由正常 Portal 接口验证。
lab.sql(f"""
CREATE TEMPORARY TABLE e2_picker(n INT PRIMARY KEY);
INSERT INTO e2_picker WITH RECURSIVE nums(n) AS (
 SELECT 1 UNION ALL SELECT n+1 FROM nums WHERE n<101
) SELECT n FROM nums;
SET @svc=(SELECT MIN(id) FROM fg_service);
SET @cat=(SELECT MIN(id) FROM fg_api_category);
INSERT INTO fg_application(developer_id,code,name,status)
 SELECT {developer},CONCAT('e2-pick-{spice}-',n),CONCAT('E2 应用 ',n),'ACTIVE' FROM e2_picker;
INSERT INTO fg_api(service_id,method,public_path,upstream_path,is_public,required_scope,enabled)
 SELECT @svc,'GET',CONCAT('/e2-pick-{spice}/',n),'/demo/fast/1',0,'demo:read',1 FROM e2_picker;
INSERT INTO fg_api_listing(api_id,category_id,title,summary,doc_text,status)
 SELECT id,@cat,CONCAT('E2 商品 ',SUBSTRING_INDEX(public_path,'/',-1)),'E2 分页样本','','LISTED'
 FROM fg_api WHERE public_path LIKE '/e2-pick-{spice}/%';
SET @period=DATE_FORMAT(UTC_TIMESTAMP(3),'%Y%m');
INSERT INTO fg_entitlement_grant(source_type,source_id,application_id,api_id,period_yyyymm,units)
 SELECT 'FREE_TRIAL',10000000+id,{app},id,@period,5
 FROM fg_api WHERE public_path LIKE '/e2-pick-{spice}/%';
INSERT INTO fg_api_subscription(application_id,api_id,period_yyyymm,effective_at,expires_at,grant_id,units_snapshot)
 SELECT {app},api_id,@period,DATE_FORMAT(UTC_DATE(),'%Y-%m-01'),
 DATE_FORMAT(UTC_DATE()+INTERVAL 1 MONTH,'%Y-%m-01'),id,5
 FROM fg_entitlement_grant WHERE application_id={app};
INSERT INTO fg_api_quota_balance(application_id,api_id,period_yyyymm,subscription_id,total_units,remaining_units)
 SELECT {app},api_id,@period,id,5,5 FROM fg_api_subscription WHERE application_id={app};
""",True)

last_app=int(lab.sql(f"SELECT id FROM fg_application WHERE code='e2-pick-{spice}-101'"))
last_api=int(lab.sql(f"SELECT id FROM fg_api WHERE public_path='/e2-pick-{spice}/101'"))
last_listing=int(lab.sql(f"SELECT id FROM fg_api_listing WHERE api_id={last_api}"))
last_sub=int(lab.sql(f"SELECT id FROM fg_api_subscription WHERE application_id={app} AND api_id={last_api}"))

def visit(path, auth, expected):
    cursor=0
    for count in range(20):
        join='&' if '?' in path else '?'
        rows=lab.request(f'{path}{join}limit=20&afterId={cursor}',auth)
        if any(row['id']==expected for row in rows):
            assert count>=5
            return count+1
        assert rows,'分页提前结束'
        cursor=rows[-1]['id']
    raise AssertionError('目标超出测试页预算')

pages = {
    'app':visit('/portal/api/apps',token,last_app),
    'entitlement':visit('/portal/api/subscriptions?applicationId='+str(app),token,last_sub),
    'listing':visit('/admin/market/listings',lab.admin,last_listing),
}
foreign=lab.request('/portal/api/auth/login',body={'loginName':lab.browser['loginName'][:-1]+'2',
                                                 'password':lab.browser['password']})['token']
lab.request('/portal/api/subscriptions?applicationId='+str(app),foreign,expected=404)
foreign_apps=lab.request('/portal/api/apps?afterId='+str(last_app-1),foreign)
assert all(row['id']!=last_app for row in foreign_apps)
lab.save('v12-e2-workbench.json',{'exitCode':0,'fixtureCounts':[101,101,101],'pages':pages,
         'foreignAccess':404,'app':last_app,'entitlementApp':app,'subscription':last_sub,'listing':last_listing})
print('E2_WORKBENCH_PASS',flush=True)

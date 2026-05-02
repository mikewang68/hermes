#!/usr/bin/env python3
"""
feishu_dedup.py — 飞书多维表格去重
按"题目"字段找重复记录，保留最新日期，删除旧记录
"""
import json, urllib.request, urllib.error, time
from collections import Counter

CONFIG = '/program/paper/scripts/config.json'

def get_token(cfg):
    data = json.dumps({'app_id': cfg['app_id'], 'app_secret': cfg['app_secret']}).encode()
    req = urllib.request.Request(
        'https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal',
        data=data, headers={'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read())['tenant_access_token']

def fetch_all_records(token, app_token, table_id):
    """分页获取所有记录"""
    all_items = []
    page_token = None
    page = 0
    while True:
        page += 1
        url = f'https://open.feishu.cn/open-apis/bitable/v1/apps/{app_token}/tables/{table_id}/records/search'
        payload = {'page_size': 100}
        if page_token:
            payload['page_token'] = page_token
        data = json.dumps(payload).encode()
        req = urllib.request.Request(url, data=data, headers={
            'Content-Type': 'application/json', 'Authorization': f'Bearer {token}'})
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                result = json.loads(resp.read())
                items = result.get('data', {}).get('items', [])
                all_items.extend(items)
                has_more = result.get('data', {}).get('has_more', False)
                page_token = result.get('data', {}).get('page_token')
                print(f"  Page {page}: +{len(items)} records (total: {len(all_items)})")
                if not has_more:
                    break
                time.sleep(0.3)
        except Exception as e:
            print(f"  Error page {page}: {e}")
            break
    return all_items

def delete_record(token, app_token, table_id, record_id):
    url = f'https://open.feishu.cn/open-apis/bitable/v1/apps/{app_token}/tables/{table_id}/records/{record_id}'
    req = urllib.request.Request(url, data=b'{}', headers={
        'Content-Type': 'application/json', 'Authorization': f'Bearer {token}'})
    req.get_method = lambda: 'DELETE'
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read())

def main():
    with open(CONFIG) as f:
        cfg = json.load(f)

    print(f"获取 Access Token...")
    token = get_token(cfg)
    app_token = cfg['app_token']
    table_id = cfg['table_id']

    print(f"获取所有记录（可能需要几分钟）...")
    records = fetch_all_records(token, app_token, table_id)
    print(f"\n共获取 {len(records)} 条记录")

    # Build index: title -> [(date, record_id, fields), ...]
    title_map = {}
    for r in records:
        fields = r.get('fields', {})
        title = fields.get('题目', '')
        date_str = str(fields.get('日期', '') or fields.get('日期1', ''))[:10]
        if title:
            if title not in title_map:
                title_map[title] = []
            title_map[title].append({'date': date_str, 'rid': r['record_id'], 'fields': fields})

    # Find duplicates
    dups = {t: items for t, items in title_map.items() if len(items) > 1}
    print(f"重复题目: {len(dups)} 组")
    print(f"需删除记录: {sum(len(v)-1 for v in dups.values())} 条")

    # For each duplicate, sort by date desc, delete older ones
    to_delete = []
    for title, items in dups.items():
        items.sort(key=lambda x: x['date'] or '', reverse=True)
        for old in items[1:]:  # keep newest, delete rest
            to_delete.append(old)

    print(f"\n准备删除 {len(to_delete)} 条旧记录...")
    deleted = 0
    errors = 0
    for item in to_delete:
        try:
            result = delete_record(token, app_token, table_id, item['rid'])
            if result.get('code') == 0:
                print(f"  DELETE: {item['date']} | {str(item['fields'].get('题目',''))[:50]}")
                deleted += 1
            else:
                print(f"  ERROR {item['rid']}: {result.get('msg')}")
                errors += 1
            time.sleep(0.2)
        except Exception as e:
            print(f"  EXCEPTION: {e}")
            errors += 1

    print(f"\n完成！删除成功: {deleted}, 失败: {errors}")

if __name__ == '__main__':
    main()

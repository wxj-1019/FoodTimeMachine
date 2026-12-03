"""
费用追踪 API 集成测试：鉴权、离线补传的客户端 ID 幂等、记录归属校验与用户隔离。
运行方式: pytest tests/test_expenses.py -v
"""
import json

from tests.conftest import register_user


def _post_expense(client, headers, **payload):
    return client.post('/api/expenses', data=json.dumps(payload),
                       content_type='application/json', headers=headers)


def _list(client, headers):
    resp = client.get('/api/expenses', headers=headers)
    assert resp.status_code == 200, resp.data
    return json.loads(resp.data)


def _create_record(client, headers, record_id):
    resp = client.post('/api/records', headers=headers, json={
        'id': record_id, 'mode': 'travel', 'title': '费用关联记录', 'date': '2026-02-01',
    })
    assert resp.status_code in (200, 201), resp.data


def test_expenses_require_auth_and_amount(client):
    assert client.get('/api/expenses').status_code == 401
    assert client.post('/api/expenses', data='{}', content_type='application/json').status_code == 401

    headers = register_user(client, 'exp_no_amount')
    assert _post_expense(client, headers, category='餐饮').status_code == 400


def test_client_expense_id_is_idempotent(client):
    """离线补传重试时携带同一客户端 ID，服务端不得产生重复账单。"""
    headers = register_user(client, 'exp_idempotent')
    payload = {'id': 'exp_offline_0001', 'amount': 66.5, 'category': '餐饮', 'description': '离线小笼包'}

    created = _post_expense(client, headers, **payload)
    assert created.status_code == 201, created.data
    assert json.loads(created.data)['id'] == 'exp_offline_0001'

    # 相同 ID 再次提交：返回已有记录而非新建
    retried = _post_expense(client, headers, **dict(payload, amount=99))
    assert retried.status_code == 200, retried.data
    assert json.loads(retried.data)['amount'] == 66.5

    expenses = _list(client, headers)
    assert [e['id'] for e in expenses if e['id'] == 'exp_offline_0001'] == ['exp_offline_0001']
    # 客户端 ID 原样入库，离线端可据此对账
    assert next(e for e in expenses if e['id'] == 'exp_offline_0001')['amount'] == 66.5


def test_invalid_or_missing_client_id_gets_server_id(client):
    headers = register_user(client, 'exp_server_id')

    generated = json.loads(_post_expense(client, headers, amount=12).data)
    assert generated['id']  # 未提供 ID 时由服务端生成

    # 非法字符、过短、过长的客户端 ID 一律不被采信，改用服务端 ID
    for bad_id in ('exp_invalid id!', 'ab', 'x' * 65):
        resp = _post_expense(client, headers, id=bad_id, amount=12)
        assert resp.status_code == 201, resp.data
        assert json.loads(resp.data)['id'] != bad_id


def test_record_id_must_exist_and_belong_to_owner(client):
    headers_a = register_user(client, 'exp_owner_a')
    headers_b = register_user(client, 'exp_owner_b')
    _create_record(client, headers_b, 'rec-owned-by-b')

    # 他人记录 → 400，而不是外键约束导致的 500
    resp = _post_expense(client, headers_a, amount=10, record_id='rec-owned-by-b')
    assert resp.status_code == 400, resp.data
    assert '无权访问' in json.loads(resp.data)['error']
    # 不存在的记录 → 400
    assert _post_expense(client, headers_a, amount=10, record_id='rec-missing').status_code == 400
    assert _list(client, headers_a) == []

    _create_record(client, headers_a, 'rec-owned-by-a')
    own = _post_expense(client, headers_a, amount=10, record_id='rec-owned-by-a')
    assert own.status_code == 201, own.data
    assert json.loads(own.data)['record_id'] == 'rec-owned-by-a'


def test_update_expense_record_id_must_exist_and_belong_to_owner(client):
    headers_a = register_user(client, 'exp_upd_owner_a')
    headers_b = register_user(client, 'exp_upd_owner_b')
    _create_record(client, headers_b, 'rec-upd-owned-by-b')
    expense_id = json.loads(_post_expense(client, headers_a, amount=10).data)['id']

    def _put(record_id):
        return client.put(
            f'/api/expenses/{expense_id}',
            data=json.dumps({'amount': 12, 'record_id': record_id}),
            content_type='application/json',
            headers=headers_a,
        )

    # 他人的记录与不存在的记录都返回 400，而不是数据库外键错误（500）。
    assert _put('rec-upd-owned-by-b').status_code == 400
    assert _put('rec-upd-missing').status_code == 400

    _create_record(client, headers_a, 'rec-upd-owned-by-a')
    updated = _put('rec-upd-owned-by-a')
    assert updated.status_code == 200, updated.data
    assert json.loads(updated.data)['record_id'] == 'rec-upd-owned-by-a'


def test_expenses_are_isolated_per_user_and_deletable(client):
    headers_a = register_user(client, 'exp_delete_a')
    headers_b = register_user(client, 'exp_delete_b')
    expense_id = json.loads(_post_expense(client, headers_a, amount=30, category='门票').data)['id']

    assert _list(client, headers_b) == []
    assert client.delete(f'/api/expenses/{expense_id}', headers=headers_b).status_code == 404

    assert client.delete(f'/api/expenses/{expense_id}', headers=headers_a).status_code == 200
    assert _list(client, headers_a) == []
    # 重复删除返回 404：离线队列据此把删除视为已同步
    assert client.delete(f'/api/expenses/{expense_id}', headers=headers_a).status_code == 404

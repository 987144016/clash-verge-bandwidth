"""Verify subscription-scoped results across settings changes and restart."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import companion
import engine


def example_profile(uid, config):
    node = engine.Node('同名节点', None)
    return engine.ClashProfile(
        name=uid,
        scope=engine.subscription_scope(uid),
        folder=Path('.'),
        pipe='',
        config=config,
        groups=(engine.Group('测试', node.name, (node,)),),
        nodes=(node,),
        legacy_scope=engine.snapshot_scope(uid, config),
    )


def row(speed, timestamp):
    return {'mbps': speed, 'complete': True, 'round': '单测', 'time': timestamp}


def read_badge(display, scope, speed):
    applied_scope, labels, last = display.click_labels([0])
    assert applied_scope == scope and len(labels) == 1, applied_scope
    assert labels[0].endswith(f'{speed:.2f} MB/s'), labels
    return last


def main():
    a = example_profile('甲订阅', {'proxies': [{'name': '同名节点', 'server': 'old.invalid'}]})
    b = example_profile('乙订阅', {'proxies': [{'name': '同名节点', 'server': 'other.invalid'}]})
    updated = example_profile('甲订阅', {'proxies': [{'name': '同名节点', 'server': 'new.invalid'}]})
    assert a.legacy_scope != updated.legacy_scope and a.scope == updated.scope
    timestamp = '2026-12-08T15:00:00+08:00'
    with TemporaryDirectory() as folder, patch.object(companion, 'RESULTS', Path(folder) / 'results.json'):
        companion.write_json(companion.RESULTS, {
            'slots': ['同名节点'],
            'profiles': {a.legacy_scope: {'同名节点': row(1.0, timestamp)},
                         b.legacy_scope: {'同名节点': row(2.0, timestamp)}},
        })
        migrations = [(p.scope, p.legacy_scope) for p in (a, b)]
        with patch.multiple(engine, cached_node_names=lambda _: [], cached_scopes=lambda _: migrations):
            display = companion.Display()
            display.change_profile(a)
            read_badge(display, a.scope, 1)
            display.remember_batch(a.scope, 101, 73_000_000, {'state': 'done', 'rounds': []})
            display.change_profile(b)
            assert read_badge(display, b.scope, 2) is None
            display.change_profile(updated)
            assert read_badge(display, a.scope, 1)['downloaded_bytes'] == 73_000_000
            display.result(a.scope, '同名节点', row(3.0, '2026-12-08T16:00:00+08:00'))

            restarted = companion.Display()
            restarted.change_profile(replace(updated, legacy_scope=a.legacy_scope))
            assert read_badge(restarted, a.scope, 3)['downloaded_bytes'] == 73_000_000
            restarted.result(a.scope, '同名节点', {
                'mbps': None, 'complete': False, 'round': '单测',
                'time': '2026-12-08T16:01:00+08:00', 'error': '节点在 TLS 握手时中断',
            })
            applied, badges, _ = restarted.click_labels([0])
            assert applied == a.scope and '3.00 MB/s!' in badges[0]
            assert '节点在 TLS 握手时中断' in badges[0] and '上次成功 3.00 MB/s' in badges[0]
            assert restarted.saved['profiles'][a.scope]['同名节点']['mbps'] is None
            restart_again = companion.Display()
            restart_again.change_profile(updated)
            assert '3.00 MB/s!' in restart_again.click_labels([0])[1][0]
            restart_again.result(a.scope, '同名节点', row(4.0, '2026-12-08T16:02:00+08:00'))
            read_badge(restart_again, a.scope, 4)
            restarted.change_profile(b)
            read_badge(restarted, b.scope, 2)
    print('旧结果迁移、同名节点隔离、切回订阅、订阅更新和重启均通过')


if __name__ == '__main__':
    main()

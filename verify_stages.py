"""Exercise the same one-click and node endpoints as the Clash buttons."""
from base64 import b64decode
from collections import defaultdict
from contextlib import contextmanager
import http.client
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

import companion
import engine


class FixtureCore:
    def __init__(self, unavailable, later_batch_faster):
        self.unavailable = unavailable
        self.later_batch_faster = later_batch_faster
        self.started = defaultdict(set)
        self.completed_before_start = defaultdict(list)
        self.completed = defaultdict(int)
        self.downloaded_bytes = 0
        self.running = defaultdict(int)
        self.peaks = defaultdict(int)
        self.start_barriers = {}
        self.lock = threading.Lock()

    def measure(self, name, stop, size, seconds, **options):
        with self.lock:
            assert name not in self.started[size], (size, name)
            self.started[size].add(name)
            self.completed_before_start[size].append(self.completed[size])
            self.running[size] += 1
            self.peaks[size] = max(self.peaks[size], self.running[size])
            # The grouped refinement cases below deliberately exercise ten
            # workers. Hold their first ten samples together so a busy test
            # machine cannot make the scheduler start a replacement early.
            barrier = None
            if size in {1_000_000, 2_000_000} and len(self.started[size]) <= 10:
                barrier = self.start_barriers.setdefault(size, threading.Barrier(10))
        if barrier:
            barrier.wait(timeout=2)
        try:
            node = int(name.split('-')[-1])
            if stop.wait(0.07 if node == 50 else 0.022):
                raise engine.Stopped
            if node in self.unavailable:
                raise engine.SpeedTestError('测试节点无法下载')
            seconds = node / 10 if self.later_batch_faster and size == 1_000_000 else 10 / node
            with self.lock:
                self.downloaded_bytes += size
            return engine.Download(size, seconds, True)
        finally:
            with self.lock:
                self.running[size] -= 1
                self.completed[size] += 1

    def download_total(self):
        return self.downloaded_bytes


@contextmanager
def fixture(count, unavailable, *, later_batch_faster=False, inactive=0):
    nodes = tuple(engine.Node(f'节点-{i}', None) for i in range(1, count + 1))
    profile = SimpleNamespace(
        name='测试订阅',
        scope='3' * 64,
        legacy_scope=None,
        nodes=nodes,
        groups=(engine.Group('分组一', nodes[0].name, nodes[:count // 2 + 1]),
                engine.Group('分组二', nodes[-1].name, nodes[count // 2:])),
    )
    core = FixtureCore(unavailable, later_batch_faster)

    @contextmanager
    def fixture_core(*args):
        yield core

    with TemporaryDirectory() as folder, patch.multiple(
        companion, RESULTS=Path(folder) / 'results.json',
    ), patch.multiple(engine, connect_clash=lambda: profile, cached_scopes=lambda _: [],
                      cached_node_names=lambda _: [f'旧节点-{i}' for i in range(inactive)], test_core=fixture_core):
        server = companion.ThreadingHTTPServer((engine.LOCALHOST, 0), companion.BaseHTTPRequestHandler)
        port = server.server_address[1]
        app = companion.Companion({'port': port, 'command': 'verify', 'display': 'fixture'})
        server.RequestHandlerClass = companion.handler_for(app)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def request(method, path):
            connection = http.client.HTTPConnection(engine.LOCALHOST, port, timeout=1)
            try:
                connection.request(method, path, headers={'Authorization': 'Bearer verify'})
                with connection.getresponse() as response:
                    assert response.status == 200
                    if response.headers.get_content_type() == 'text/plain':
                        return response.read().decode()
                    return json.load(response)
            finally:
                connection.close()

        def finish(path):
            request('POST', path)
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                status = request('GET', '/status')
                if status['state'] != 'running':
                    assert status['state'] == 'done', status
                    return status
                time.sleep(0.008)
            raise AssertionError(f'测速未及时完成 {path}')

        try:
            yield core, request, finish, profile.scope
        finally:
            server.shutdown()
            server.server_close()


def describe_rounds(status):
    assert not status.get('best'), status
    return [(r['phase'], r['total'], r['passed'], r['workers']) for r in status['rounds']]


def main():
    with fixture(9, set(), inactive=265) as (core, request, finish, scope):
        finish('/silent-run')
        stale = request('GET', '/click-state?slots=0,1,2,3,4,5,6,7,8')
        assert 'MB/s' not in stale
        def cards():
            lines = request('GET', '/card-state').splitlines()[3:]
            fields = [line.split('\t') for line in lines if not line.startswith('usage\t')]
            return {b64decode(row[5]).decode(): row for row in fields}
        current = cards()
        assert len(current) == 9
        slot = current['节点-6'][0]
        assert slot == '270' and 'MB/s' in current['节点-6'][3] and '初筛' in current['节点-6'][4]
        finish('/node/' + slot + '/' + scope)
        assert core.started[8_000_000] == {'节点-6'} and '单测' in cards()['节点-6'][4]
        print('旧页面编号失配时，9 个节点按名称回填且单测命中正确节点')

    with fixture(8, set()) as (core, _, finish, _):
        status = finish('/silent-run')
        assert describe_rounds(status) == [('初筛', 8, 8, 8), ('复测', 3, 3, 3)], status
        assert core.started[4_000_000] == {'节点-8', '节点-7', '节点-6'}
        print('8 个节点初筛后只复测最快的 3 个')

    with fixture(5, set()) as (core, _, finish, _):
        status = finish('/silent-run')
        assert describe_rounds(status) == [('测速', 5, 5, 5)], status
        assert core.peaks[4_000_000] == 5 and len(core.started) == 1
        print('5 个节点一轮并发测完')

    with fixture(8, {1, 2, 3, 4, 5}) as (core, _, finish, _):
        status = finish('/silent-run')
        assert describe_rounds(status) == [('初筛', 8, 3, 8), ('复测', 3, 3, 3)], status
        assert core.started[4_000_000] == {'节点-6', '节点-7', '节点-8'}
        print('初筛只剩 3 个时，全部一起复测')

    with fixture(50, set(), later_batch_faster=True) as (core, _, finish, _):
        status = finish('/silent-run')
        assert describe_rounds(status) == [('初筛', 50, 50, 8), ('第2轮', 15, 15, 10), ('复测', 5, 5, 5)], status
        assert core.peaks[1_000_000] == 10
        assert core.completed_before_start[1_000_000][10] == 10
        assert core.started[4_000_000] == {'节点-36', '节点-37', '节点-38', '节点-39', '节点-40'}
        print('50 → 15 → 5。第二轮两组全测完后合并排序')

    with fixture(122, {116, 120}) as (core, request, finish, scope):
        status = finish('/silent-run')
        assert describe_rounds(status) == [('初筛', 122, 120, 8), ('第2轮', 36, 36, 10),
                                           ('第3轮', 11, 11, 10), ('复测', 4, 4, 4)], status
        second = core.started[1_000_000]
        assert {'节点-85', '节点-122'} <= second and not {'节点-84', '节点-120'} & second
        assert core.peaks[2_000_000] == 10 and core.completed_before_start[2_000_000][10] == 10
        labels = request('GET', '/click-state?slots=120,119')
        assert '120\t#dff4e9\t#144d3d\t48.40 MB/s' in labels, labels
        assert '119\t#fdecee\t#8e2935\t下载失败' in labels, labels
        print('122 → 36 → 11 → 4。第二轮和第三轮都按每组最多 10 个')

        status = finish('/node/108/' + scope)
        assert status['state'] == 'done' and core.started[8_000_000] == {'节点-109'}, status
        assert '87.20 MB/s' in request('GET', '/click-state?slots=108'), status
        print('单节点点击测速结果正常回填')


if __name__ == '__main__':
    main()

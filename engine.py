import base64
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from errno import EBUSY, EINVAL
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
from queue import Queue
import secrets
import shutil
import socket
import ssl
import subprocess
import tempfile
from threading import Lock
from time import monotonic, sleep
from urllib.parse import quote
from urllib.request import build_opener, ProxyHandler, Request

import yaml


DOWNLOAD_BYTES = 8_000_000
TEST_HOST = 'speed.cloudflare.com'
TEST_SECONDS = 12
LOCALHOST = '127.0.0.1'
PIPE_ROOT = '\\\\.\\pipe\\'
VERGE_FOLDER = 'io.github.clash-verge-rev.clash-verge-rev'
NODE_TYPES_TO_SKIP = {'Direct', 'Compatible', 'Reject', 'RejectDrop', 'Pass', 'PassRule', 'Dns'}


class SpeedTestError(Exception):
    pass


class Stopped(Exception):
    pass


class PipeConnection(http.client.HTTPConnection):
    def __init__(self, path):
        super().__init__('localhost')
        self.path = path

    def connect(self):
        for attempt in range(3):
            try:
                self.stream = open(self.path, 'r+b', buffering=0)
                break
            except OSError as exc:
                if attempt == 2 or exc.errno not in {EBUSY, EINVAL}:
                    raise
                sleep(0.04)
        self.sock = self

    def send(self, data):
        if self.sock is None:
            self.connect()
        self.stream.write(data)

    def makefile(self, mode):
        return io.BufferedReader(self.stream)

    def close(self):
        if self.sock is not None:
            self.sock = None
            self.stream.close()


def controller(pipe, path, value=None):
    conn = PipeConnection(pipe)
    try:
        if value is None:
            conn.request('GET', path)
        else:
            conn.request('PUT', path, json.dumps(value), {'Content-Type': 'application/json'})
        with conn.getresponse() as response:
            if response.status == 204:
                return None
            if response.status != 200:
                raise SpeedTestError(f'Mihomo 接口返回 HTTP {response.status}')
            return json.load(response)
    finally:
        conn.close()


def read_yaml(path):
    with path.open(encoding='utf-8-sig') as source:
        value = yaml.safe_load(source)
    return value if isinstance(value, dict) else {}


@dataclass(frozen=True)
class Node:
    name: str
    delay: int | None


@dataclass(frozen=True)
class Group:
    name: str
    chosen: str | None
    nodes: tuple[Node, ...]


@dataclass(frozen=True)
class ClashProfile:
    name: str
    scope: str
    folder: Path
    pipe: str
    config: dict
    groups: tuple[Group, ...]
    nodes: tuple[Node, ...]
    legacy_scope: str | None = None


def snapshot_scope(uid, config):
    source = [uid, config.get('proxies'), config.get('proxy-providers')]
    return hashlib.sha256(yaml.safe_dump(source, sort_keys=True).encode()).hexdigest()


def subscription_scope(uid):
    return hashlib.sha256(f'clash-profile:{uid}'.encode()).hexdigest()


def configured_profiles(folder):
    root = (folder / 'profiles').resolve()
    try:
        index = read_yaml(folder / 'profiles.yaml')
    except (OSError, yaml.YAMLError):
        return
    for item in index.get('items') or []:
        if item.get('type') not in {'local', 'remote'} or not item.get('file'):
            continue
        path = (root / item['file']).resolve()
        if path.is_relative_to(root) and path.is_file():
            yield item, path


def cached_profiles(folder):
    for item, path in configured_profiles(folder):
        try:
            yield item, read_yaml(path)
        except (OSError, yaml.YAMLError):
            continue


def cached_scopes(folder):
    for item, config in cached_profiles(folder):
        uid = item.get('uid')
        if uid:
            yield subscription_scope(uid), snapshot_scope(uid, config)


def cached_node_names(folder):
    for _, config in cached_profiles(folder):
        for node in config.get('proxies') or []:
            if isinstance(node, dict) and isinstance(node.get('name'), str):
                yield node['name']
        for provider in (config.get('proxy-providers') or {}).values():
            for node in provider.get('payload') or []:
                if isinstance(node, dict) and isinstance(node.get('name'), str):
                    override = provider.get('override') or {}
                    yield (override.get('additional-prefix', '') + node['name']
                           + override.get('additional-suffix', ''))


def resolve_selected(name, proxies, nodes):
    seen = set()
    while name and name not in seen:
        if name in nodes:
            return name
        seen.add(name)
        name = proxies.get(name, {}).get('now')
    return None


def connect_clash():
    folder = Path(os.environ['APPDATA']) / VERGE_FOLDER
    config_path = folder / 'clash-verge.yaml'
    profiles_path = folder / 'profiles.yaml'
    try:
        revision = (config_path.stat().st_mtime_ns, profiles_path.stat().st_mtime_ns)
        config = read_yaml(config_path)
        profiles = read_yaml(profiles_path)
    except (OSError, yaml.YAMLError) as exc:
        raise SpeedTestError('请先打开 Clash Verge，并启用一个订阅。') from exc

    try:
        pipes = os.listdir(PIPE_ROOT)
    except OSError:
        pipes = []
    candidates = [config.get('external-controller-pipe'), *(
        PIPE_ROOT + p for p in pipes if p.startswith('verge-mihomo-production-')
    )]
    for pipe in dict.fromkeys(filter(None, candidates)):
        try:
            proxies = controller(pipe, '/proxies')['proxies']
            providers = controller(pipe, '/providers/proxies')['providers']
            break
        except (OSError, http.client.HTTPException, SpeedTestError):
            continue
    else:
        raise SpeedTestError('暂时读不到 Clash 节点。请确认 Clash Verge 正在运行，再点「刷新」。')

    inline = dict.fromkeys(p['name'] for p in config.get('proxies') or [])
    metadata = {name: proxies[name] for name in inline if name in proxies}
    seen = set(metadata)
    duplicates = set()
    for name in config.get('proxy-providers') or {}:
        for node in providers.get(name, {}).get('proxies') or []:
            if node['name'] in seen:
                duplicates.add(node['name'])
            seen.add(node['name'])
            metadata[node['name']] = node
    nodes = {
        name: Node(name, history[-1].get('delay') if (history := node.get('history')) else None)
        for name, node in metadata.items()
        if name not in duplicates and node.get('type') not in NODE_TYPES_TO_SKIP
    }
    groups = []
    for group in config.get('proxy-groups') or []:
        view = proxies.get(group['name'], {})
        members = tuple(nodes[name] for name in dict.fromkeys(view.get('all') or []) if name in nodes)
        if members:
            groups.append(Group(group['name'], resolve_selected(view.get('now'), proxies, nodes), members))
    if not groups and nodes:
        groups.append(Group('全部节点', resolve_selected('GLOBAL', proxies, nodes), tuple(nodes.values())))
    if not groups:
        raise SpeedTestError('当前配置没有可测速的节点。请在 Clash 检查订阅，再点「刷新」。')

    if revision != (config_path.stat().st_mtime_ns, profiles_path.stat().st_mtime_ns):
        raise SpeedTestError('Clash 正在切换订阅，请稍后再试。')
    uid = profiles.get('current')
    name = next((p.get('name') for p in profiles.get('items') or [] if p.get('uid') == uid), None)
    legacy_scope = snapshot_scope(uid, config)
    scope = subscription_scope(uid) if uid else legacy_scope
    return ClashProfile(name or '当前订阅', scope, folder, pipe, config, tuple(groups), tuple(nodes.values()), legacy_scope)


def mihomo_path():
    for root in filter(None, [os.getenv('ProgramFiles'), os.getenv('ProgramW6432'), os.getenv('LOCALAPPDATA')]):
        for folder in (Path(root), Path(root) / 'Programs'):
            executable = folder / 'Clash Verge' / 'verge-mihomo.exe'
            if executable.is_file():
                return executable
    raise SpeedTestError('找不到 Clash Verge 自带的 Mihomo 内核。请检查 Clash Verge 的安装。')


def provider_snapshot(provider, app_dir, target):
    url = provider.get('url')
    if not url:
        return None
    local = provider.get('path') or 'proxies/' + hashlib.md5(url.encode()).hexdigest()
    cached = (app_dir / local).resolve()
    if cached.is_relative_to(app_dir.resolve()) and cached.is_file():
        return str(cached)
    if provider.get('proxy') not in {None, '', 'DIRECT'}:
        return None
    headers = {'User-Agent': 'Clash.Meta'}
    for key, value in (provider.get('header') or {}).items():
        if isinstance(value, list):
            value = ', '.join(str(item) for item in value)
        headers[key] = str(value)
    opener = build_opener(ProxyHandler({}))
    try:
        with opener.open(Request(url, headers=headers), timeout=7) as reply:
            limit = int(provider.get('size-limit') or 0)
            if limit > 0:
                data = reply.read(limit + 1)
                if len(data) > limit:
                    return None
                target.write_bytes(data)
            else:
                with target.open('wb') as output:
                    shutil.copyfileobj(reply, output)
    except (OSError, ValueError):
        return None
    return target.name if target.stat().st_size else None


def isolated_config(profile, pipe, endpoints, auth, scratch, stop):
    active = profile.config
    providers = {}
    for index, (name, provider) in enumerate((active.get('proxy-providers') or {}).items()):
        if stop.is_set():
            raise Stopped
        copy = {**provider, 'health-check': {'enable': False}, 'interval': 0}
        if copy.get('type') == 'http':
            snapshot = provider_snapshot(provider, profile.folder, scratch / f'provider-{index}.yaml')
            if snapshot:
                copy.update(type='file', path=snapshot)
            else:
                # Let Mihomo resolve provider-specific proxy routes inside the temporary core.
                copy.pop('path', None)
        elif copy.get('type') == 'file' and copy.get('path'):
            copy['path'] = str((profile.folder / copy['path']).resolve())
        providers[name] = copy

    groups = [{**group, 'lazy': True} for group in active.get('proxy-groups') or []]
    listeners = []
    for port, selector in endpoints:
        groups.append({'name': selector, 'type': 'select', 'proxies': ['REJECT'],
                       'include-all-proxies': True, 'use': list(providers)})
        listeners.append({'name': selector, 'type': 'mixed', 'port': port, 'listen': LOCALHOST,
                          'proxy': selector, 'udp': False})
    return {
        'mode': 'rule', 'log-level': 'warning', 'allow-lan': False,
        'ipv6': active.get('ipv6', True), 'listeners': listeners,
        'authentication': [auth], 'external-controller-pipe': pipe,
        'profile': {'store-selected': False, 'store-fake-ip': False},
        'proxies': active.get('proxies') or [], 'proxy-providers': providers,
        'proxy-groups': groups, 'rules': ['MATCH,REJECT'],
    }


@dataclass(frozen=True)
class Download:
    bytes_received: int
    seconds: float
    complete: bool

    @property
    def mb_per_second(self):
        return self.bytes_received / self.seconds / 1_000_000


class TestListener:
    def __init__(self, pipe, port, selector, auth, tls, control_lock):
        self.pipe = pipe
        self.port = port
        self.selector = '/proxies/' + quote(selector, safe='')
        self.proxy_auth = 'Basic ' + base64.b64encode(auth.encode('ascii')).decode('ascii')
        self.tls = tls
        self.control_lock = control_lock

    def bind_node(self, name, stop):
        # Mihomo's Windows pipe can reject simultaneous opens. Each worker
        # releases this lock before downloading through its own listener.
        with self.control_lock:
            if stop.is_set():
                raise Stopped
            try:
                view = controller(self.pipe, self.selector)
                if name not in view.get('all', []):
                    raise SpeedTestError('测速内核未载入该节点')
                controller(self.pipe, self.selector, {'name': name})
                if controller(self.pipe, self.selector).get('now') != name:
                    raise SpeedTestError('测速请求未绑定到该节点')
            except (OSError, http.client.HTTPException) as exc:
                raise SpeedTestError('该节点的本地测速线路暂时不可用') from exc

    def measure(self, name, stop, size, seconds, minimum_bytes):
        self.bind_node(name, stop)
        idle = min(seconds, 6)
        conn = http.client.HTTPSConnection(LOCALHOST, self.port, timeout=idle, context=self.tls)
        conn.set_tunnel(TEST_HOST, 443, headers={'Proxy-Authorization': self.proxy_auth})
        received = 0
        start = monotonic()
        try:
            conn.request('GET', f'/__down?bytes={size}', headers={'Accept-Encoding': 'identity', 'Cache-Control': 'no-cache'})
            transfer_socket = conn.sock
            with conn.getresponse() as response:
                if response.status != 200:
                    raise SpeedTestError(f'测速服务器返回 HTTP {response.status}')
                # Cloudflare can omit Content-Length. Bound reads even on a chunked response.
                content_type = response.getheader('Content-Type', '').split(';', 1)[0].strip()
                if content_type not in {'application/octet-stream', 'application/binary'}:
                    raise SpeedTestError('测速服务器返回了非测试数据')
                while received < size:
                    if stop.is_set():
                        raise Stopped
                    remaining = seconds - (monotonic() - start)
                    if remaining <= 0:
                        raise TimeoutError
                    transfer_socket.settimeout(min(idle, remaining))
                    chunk = response.read1(min(256_000, size - received))
                    if not chunk:
                        break
                    received += len(chunk)
        except TimeoutError as exc:
            if stop.is_set():
                raise Stopped from exc
            if received >= minimum_bytes:
                return Download(received, monotonic() - start, False)
            raise SpeedTestError('连接或下载超时') from exc
        except ssl.SSLCertVerificationError as exc:
            raise SpeedTestError('无法验证测速服务器的 TLS 连接') from exc
        except ssl.SSLError as exc:
            raise SpeedTestError('节点在 TLS 握手时中断') from exc
        except (OSError, http.client.HTTPException) as exc:
            if stop.is_set():
                raise Stopped from exc
            raise SpeedTestError('节点连接中断或无法访问测速服务器') from exc
        finally:
            conn.close()
        if received != size:
            raise SpeedTestError('测速下载提前断开')
        return Download(received, monotonic() - start, True)


class TestCore:
    def __init__(self, pipe, endpoints, auth):
        self.pipe = pipe
        self.available = Queue()
        tls = ssl.create_default_context()
        control_lock = Lock()
        self.control_lock = control_lock
        self.listeners = tuple(TestListener(pipe, port, name, auth, tls, control_lock) for port, name in endpoints)
        self.selector = self.listeners[0].selector
        for listener in self.listeners:
            self.available.put(listener)

    def measure(self, name, stop, size=DOWNLOAD_BYTES, seconds=TEST_SECONDS, *, minimum_bytes=128_000):
        listener = self.available.get()
        try:
            return listener.measure(name, stop, size, seconds, minimum_bytes)
        finally:
            self.available.put(listener)

    def download_total(self):
        with self.control_lock:
            try:
                value = controller(self.pipe, '/connections').get('downloadTotal')
            except (OSError, SpeedTestError, http.client.HTTPException):
                return None
        return value if isinstance(value, int) else None


@contextmanager
def test_core(profile, stop, expected_nodes=(), workers=1):
    nonce = secrets.token_hex(12)
    pipe = PIPE_ROOT + 'clash-bandwidth-' + nonce
    auth = 'speed:' + nonce
    with ExitStack() as reservations:
        endpoints = []
        for index in range(workers):
            sock = reservations.enter_context(socket.socket())
            sock.bind((LOCALHOST, 0))
            endpoints.append((sock.getsockname()[1], f'bandwidth-{nonce}-{index + 1}'))
    with tempfile.TemporaryDirectory(prefix='ClashBandwidth-') as scratch:
        config = isolated_config(profile, pipe, endpoints, auth, Path(scratch), stop)
        if stop.is_set():
            raise Stopped
        env = os.environ.copy()
        for key in list(env):
            if key.upper().startswith(('CLASH_', 'MIHOMO_')):
                env.pop(key)
        env['SAFE_PATHS'] = str(profile.folder)
        proc = subprocess.Popen(
            [str(mihomo_path()), '-d', scratch, '-f', '-'], stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        try:
            with proc.stdin as stdin:
                stdin.write(yaml.safe_dump(config, allow_unicode=True).encode('utf-8'))
            ready = monotonic() + 24
            path = '/proxies/' + quote(endpoints[0][1], safe='')
            expected_nodes = set(expected_nodes)
            ports_ready = False
            while True:
                if stop.is_set():
                    raise Stopped
                if proc.poll() is not None:
                    raise SpeedTestError('独立测速内核启动失败')
                try:
                    state = controller(pipe, path)
                    if not ports_ready:
                        for port, _ in endpoints:
                            with socket.create_connection((LOCALHOST, port), timeout=0.25):
                                pass
                        ports_ready = True
                    options = set(state.get('all') or []) - {'REJECT'}
                    if options and (expected_nodes <= options or monotonic() >= ready):
                        break
                except (OSError, http.client.HTTPException, SpeedTestError):
                    pass
                if monotonic() >= ready:
                    raise SpeedTestError('测速内核未能及时读取订阅。请检查订阅可用性后重试。')
                stop.wait(0.15)
            yield TestCore(pipe, endpoints, auth)
        finally:
            if proc.poll() is None:
                proc.terminate()
            proc.wait(timeout=5)

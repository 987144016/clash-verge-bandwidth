import argparse
from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, replace
from datetime import datetime
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import json
from math import ceil
import os
from pathlib import Path
import queue
import secrets
import socket
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import font as tkfont, ttk

from PIL import Image, ImageDraw, ImageFont
import pystray

import engine
import windows_clash
import windows_hotkey


APP_NAME = 'Clash 下载测速'
DATA = Path(os.environ['LOCALAPPDATA']) / 'ClashBandwidth'
SETTINGS = DATA / 'settings.json'
RESULTS = DATA / 'results.json'
LABEL_W, LABEL_H, COLUMNS, SCALE = 91, 23, 8, 2
DELAY_W, METRIC_GAP, METRIC_INSET = 54, 3, 8
METRICS_W = LABEL_W + DELAY_W + METRIC_GAP
WINDOWS_FONTS = Path(os.environ['WINDIR']) / 'Fonts'
CLASH_DATA = Path(os.environ['APPDATA']) / engine.VERGE_FOLDER
LABEL_COLORS = {
    'waiting': ('#edf1f5', '#344157'),
    'screen': ('#edf2fb', '#304367'),
    'result': ('#dff4e9', '#144d3d'),
    'error': ('#fdecee', '#8e2935'),
    'previous': ('#fff1d5', '#6b410b'),
}


@dataclass(frozen=True)
class TestRound:
    label: str
    size: int
    seconds: int
    workers: int
    minimum_bytes: int = 128_000
    grouped: bool = False


FINAL_GROUP_SIZE = 5
SCREEN = TestRound('初筛', 512_000, 6, 8, 32_000)
REFINE = TestRound('复筛', 1_000_000, 8, 10, 64_000, grouped=True)
RETEST = TestRound('复测', 4_000_000, 10, FINAL_GROUP_SIZE)
SMALL_BATCH = replace(RETEST, label='测速')
SINGLE = TestRound('单测', engine.DOWNLOAD_BYTES, engine.TEST_SECONDS, 1)


def read_json(path, default):
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return default


def write_json(path, value):
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
    tmp.replace(path)


def settings():
    DATA.mkdir(parents=True, exist_ok=True)
    if SETTINGS.exists():
        return read_json(SETTINGS, {})
    with socket.socket() as sock:
        sock.bind((engine.LOCALHOST, 0))
        port = sock.getsockname()[1]
    config = {'port': port, 'display': secrets.token_hex(14), 'command': secrets.token_hex(24)}
    write_json(SETTINGS, config)
    return config


def gauge_icon():
    icon = Image.new('RGBA', (64, 64))
    draw = ImageDraw.Draw(icon)
    draw.rounded_rectangle((1, 1, 62, 62), radius=13, fill='#11564e')
    draw.arc((12, 14, 52, 54), 199, 341, fill='#e7fff5', width=4)
    draw.line((32, 38, 44, 26), fill='#e7fff5', width=4)
    draw.ellipse((28, 34, 36, 42), fill='#e7fff5')
    return icon


def css_string(value):
    # Match the literal newline supplied by the compact card's title attribute.
    return '"' + ''.join(f'\\{ord(ch):x} ' if ch in '\\"' or ord(ch) < 32 else ch for ch in value) + '"'


def merge_measurements(current, incoming):
    if not current:
        return incoming
    newer, older = incoming, current
    if (current.get('time') or '') > (incoming.get('time') or ''):
        newer, older = current, incoming
    if newer.get('mbps') is not None:
        return newer
    previous = newer.get('last_success')
    older_success = older if older.get('mbps') is not None else older.get('last_success')
    if older_success and (not previous or (older_success.get('time') or '') > (previous.get('time') or '')):
        return {**newer, 'last_success': {key: older_success.get(key) for key in ('mbps', 'complete', 'time')}}
    return newer


class Display:
    def __init__(self):
        self.saved = read_json(RESULTS, {'slots': [], 'profiles': {}})
        self.saved.setdefault('last_batches', {})
        self.profile = None
        self.active_labels = set()
        self.changed = threading.Condition()
        self.generation = 0
        self.rendered = (-1, b'')
        self.number_font = ImageFont.truetype(str(WINDOWS_FONTS / 'seguisb.ttf'), 14 * SCALE)
        self.han_font = ImageFont.truetype(str(WINDOWS_FONTS / 'msyh.ttc'), 13 * SCALE)
        self.adopt_legacy(engine.cached_scopes(CLASH_DATA))
        self.add_slots(engine.cached_node_names(CLASH_DATA))

    def adopt_legacy(self, pairs):
        with self.changed:
            histories = self.saved['profiles']
            changed = False
            for scope, legacy in pairs:
                if scope == legacy or not histories.get(legacy):
                    continue
                current = histories.setdefault(scope, {})
                for name, row in histories[legacy].items():
                    saved = current.get(name)
                    merged = merge_measurements(row, saved) if saved else row
                    if merged != saved:
                        current[name] = merged
                        changed = True
            if changed:
                write_json(RESULTS, self.saved)
                self.notify()

    def add_slots(self, names):
        with self.changed:
            slots = self.saved['slots']
            known = set(slots)
            new = [name for name in dict.fromkeys(names) if name not in known]
            if new:
                slots.extend(new)
                write_json(RESULTS, self.saved)
                self.notify()

    def change_profile(self, profile):
        with self.changed:
            previous = self.profile.scope if self.profile else None
            previous_names = {n.name for n in self.profile.nodes} if self.profile else set()
            names = tuple(n.name for n in profile.nodes) if profile else ()
            if profile:
                self.adopt_legacy([(profile.scope, profile.legacy_scope)])
            self.add_slots(names)
            self.profile = profile
            if previous != (profile.scope if profile else None) or previous_names != set(names):
                self.notify()

    def testing(self, scope, name):
        with self.changed:
            self.active_labels.add((scope, name))
            self.notify()

    def result(self, scope, name, row):
        with self.changed:
            self.active_labels.discard((scope, name))
            measurements = self.saved['profiles'].setdefault(scope, {})
            measurements[name] = merge_measurements(measurements.get(name), row)
            write_json(RESULTS, self.saved)
            self.notify()

    def remember_batch(self, scope, nodes, downloaded, status):
        with self.changed:
            self.saved['last_batches'][scope] = {
                'nodes': nodes, 'downloaded_bytes': downloaded, 'state': status['state'],
                'rounds': status['rounds'],
                'time': datetime.now().astimezone().isoformat(timespec='seconds'),
            }
            write_json(RESULTS, self.saved)

    def clear_active(self):
        with self.changed:
            if self.active_labels:
                self.active_labels.clear()
                self.notify()

    def notify(self):
        self.generation += 1
        self.changed.notify_all()

    def stylesheet(self, base):
        proxy_title = ('.base-page:has(> .base-container.no-padding) > '
                       'header[data-tauri-drag-region]:has(> .MuiBox-root > .MuiButtonGroup-root + .MuiButton-root) '
                       '> .MuiTypography-root')
        result = [f'{proxy_title}::after {{ content: "CVRSpeed:group"; display: inline-block; '
                  'margin-inline-start: 10px; font: 400 15px/27px system-ui; '
                  'width: 118px; height: 27px; vertical-align: middle; white-space: nowrap; '
                  'overflow: hidden; color: transparent; pointer-events: none; }']
        with self.changed:
            names = tuple(self.saved['slots'])
        for index, name in enumerate(names):
            compact_name = f'[title={css_string(name + chr(10))}]'
            regular_name = f'.MuiListItemText-root[title={css_string(name)}]'
            compact = f'.MuiListItemButton-root > {compact_name} + div'
            regular = f'.MuiListItemButton-root > {regular_name} + div'
            card = f'.MuiListItemButton-root:has(> :is({compact_name}, {regular_name}))'
            selector = f':is({compact}, {regular})'
            x = -(index % COLUMNS) * LABEL_W
            y = -(index // COLUMNS) * LABEL_H
            result.extend([
                f'{card} {{ padding-inline-end: {METRICS_W + METRIC_INSET}px !important; }}',
                f'{selector} {{ display: flex !important; align-items: center; justify-content: flex-start; '
                f'position: absolute; inset-inline-end: {METRIC_INSET}px; top: 50%; transform: translateY(-50%); '
                f'width: {METRICS_W}px; min-width: 0; margin-inline: 0; gap: {METRIC_GAP}px; }}',
                f'{selector} > * {{ margin-inline-start: auto; }}',
                f'{selector}::before {{ width: {LABEL_W}px; height: {LABEL_H}px; '
                f'flex: 0 0 auto; display: block; pointer-events: none; overflow: hidden; white-space: nowrap; '
                f'font: 400 12px/{LABEL_H}px system-ui; color: transparent; '
                f'background: url("{base}/board.png") {x}px {y}px / {COLUMNS * LABEL_W}px auto no-repeat; }}',
                f'{compact}::before {{ content: "CVRBadge:{index}m"; }}',
                f'{regular}::before {{ content: "CVRBadge:{index}r"; }}',
            ])
        return '\n'.join(result).encode()

    def label(self, scope, name, row):
        if (scope, name) in self.active_labels:
            return '测速中', 'waiting'
        if not row:
            return '待测', 'waiting'
        phase = row.get('round') or ''
        if row.get('mbps') is None:
            previous = row.get('last_success')
            if previous:
                return f"{previous['mbps']:.2f} MB/s!", 'previous'
            failed = '复测失败' if phase in {'复筛', '复测', '决赛'} else '下载失败'
            return failed, 'error'
        speed = f"{row['mbps']:.2f} MB/s" + ('' if row['complete'] else '*')
        kind = 'screen' if phase in {'初筛', '复筛'} or phase.endswith('轮') else 'result'
        return speed, kind

    def click_labels(self, indexes=None):
        with self.changed:
            if self.profile is None:
                return '', [], None
            scope = self.profile.scope
            names = self.saved['slots']
            active = {n.name for n in self.profile.nodes}
            rows = self.saved['profiles'].get(scope, {})
            named = indexes is None
            if named:
                indexes = range(len(names))
            labels = []
            for index in indexes:
                if index >= len(names) or names[index] not in active:
                    continue
                row = rows.get(names[index])
                label, kind = self.label(scope, names[index], row)
                background, foreground = LABEL_COLORS[kind]
                entry = f'{index}\t{background}\t{foreground}\t{label}'
                if row and kind in {'error', 'previous'}:
                    reason = row.get('error') or '下载未完成'
                    entry += f'\t本次测速失败 · {reason}'
                    if previous := row.get('last_success'):
                        stamp = (previous.get('time') or '').replace('T', ' ')[:19]
                        entry += f" · 上次成功 {previous['mbps']:.2f} MB/s {stamp}"
                if named:
                    if kind not in {'error', 'previous'}:
                        entry += '\t'
                    if row and kind != 'waiting':
                        stamp = (row.get('time') or '').replace('T', ' ')[:19]
                        entry += (' · ' if kind in {'error', 'previous'} else '') + stamp
                        if row.get('round'):
                            entry += ' · ' + row['round']
                        if row.get('mbps') is not None and not row.get('complete'):
                            entry += ' · 限时样本'
                    entry += '\t' + b64encode(names[index].encode()).decode('ascii')
                labels.append(entry)
            return scope, labels, self.saved['last_batches'].get(scope)

    def image(self):
        with self.changed:
            version = self.generation
            if self.rendered[0] == version:
                return self.rendered
            slots = self.saved['slots']
            height = max(1, (len(slots) + COLUMNS - 1) // COLUMNS) * LABEL_H
            board = Image.new('RGBA', (COLUMNS * LABEL_W * SCALE, height * SCALE))
            draw = ImageDraw.Draw(board)
            scope = self.profile.scope if self.profile else None
            records = self.saved['profiles'].get(scope, {})
            active = {n.name for n in self.profile.nodes} if self.profile else set()
            for index, name in enumerate(slots):
                if name not in active:
                    continue
                label, kind = self.label(scope, name, records.get(name))
                self.draw_label(draw, index, label, kind)
            with BytesIO() as data:
                board.save(data, format='PNG')
                self.rendered = (version, data.getvalue())
            return self.rendered

    def draw_label(self, draw, index, label, kind):
        background, foreground = LABEL_COLORS[kind]
        x = (index % COLUMNS) * LABEL_W * SCALE
        y = (index // COLUMNS) * LABEL_H * SCALE
        draw.rounded_rectangle((x, y + SCALE, x + (LABEL_W - 1) * SCALE, y + (LABEL_H - 2) * SCALE),
                               radius=5 * SCALE, fill=background)
        draw.text((x + LABEL_W * SCALE / 2, y + LABEL_H * SCALE / 2), label, fill=foreground,
                  font=self.number_font if kind in {'screen', 'result', 'previous'} else self.han_font, anchor='mm')


class Companion:
    def __init__(self, config, clash_pid=None):
        self.config = config
        self.clash_pid = clash_pid
        self.events = queue.SimpleQueue()
        self.quit = threading.Event()
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.display = Display()
        self.worker = None
        self.rounds = []
        self.status = {'state': 'idle', 'done': 0, 'total': 0, 'node': '', 'message': '点击「一键测速」开始。'}

    def refresh(self):
        try:
            profile = engine.connect_clash()
        except (engine.SpeedTestError, OSError):
            self.display.change_profile(None)
            return None
        self.display.change_profile(profile)
        return profile

    def watch(self):
        stamps = None
        file_stamps = None
        while not self.quit.is_set():
            try:
                updated = tuple((CLASH_DATA / p).stat().st_mtime_ns for p in ('profiles.yaml', 'clash-verge.yaml'))
                files = tuple((p.name, p.stat().st_mtime_ns) for p in sorted((CLASH_DATA / 'profiles').glob('*.yaml')))
                if files != file_stamps:
                    self.display.add_slots(engine.cached_node_names(CLASH_DATA))
                    file_stamps = files
            except OSError:
                updated = ()
            if updated != stamps or self.display.profile is None:
                self.refresh()
                stamps = updated
            self.quit.wait(2)

    def run(self, visible, selection='group', toggle=False, node=None, scope=None):
        if self.quit.is_set():
            return
        if visible:
            self.events.put('show')
        with self.lock:
            if self.worker and self.worker.is_alive():
                if toggle:
                    self.stop.set()
                return
            self.stop.clear()
            self.rounds = []
            self.update('running', 0, 0, '', '正在读取 Clash 节点…')
            self.worker = threading.Thread(target=self.measure, args=(selection, node, scope),
                                           name='download-test', daemon=True)
            self.worker.start()

    def update(self, state, done, total, node, message, phase='', downloaded=None):
        self.status = {'state': state, 'done': done, 'total': total, 'node': node, 'message': message,
                       'phase': phase, 'rounds': list(self.rounds), 'downloaded_bytes': downloaded}

    def measure(self, selection, node, scope):
        batch = selection == 'group'
        actual_download = None
        try:
            profile = self.refresh()
            if not profile:
                raise engine.SpeedTestError('请打开 Clash Verge 并启用订阅，再试一次。')
            group = profile.groups[0]
            if selection == 'node':
                if profile.scope != scope or not any(n.name == node for n in profile.nodes):
                    raise engine.SpeedTestError('当前订阅或节点已变化，请重新点击。')
                names = [node]
            elif selection == 'selected':
                if not group.chosen:
                    raise engine.SpeedTestError('请先选一个节点，然后按 Ctrl+Alt+T。')
                names = [group.chosen]
            else:
                names = [n.name for n in profile.nodes]
            workers = min(REFINE.workers, len(names)) if batch else 1
            self.update('running', 0, len(names), '', f'准备测速内核 · {profile.name}', '准备')
            with engine.test_core(profile, self.stop, names, workers) as core:
                if batch:
                    try:
                        results = self.run_batch(core, profile.scope, names)
                    finally:
                        actual_download = core.download_total()
                    summary = ' · '.join(f"{r['phase']} {r['passed']}/{r['total']}" for r in self.rounds)
                    if not self.rounds[-1]['passed']:
                        summary += ' · 下载均未完成'
                    if actual_download is not None:
                        summary += f' · 下载 {actual_download / 1e6:.1f} MB'
                else:
                    results = self.run_round(core, profile.scope, names, SINGLE)
                    name = names[0]
                    speed = results[name]['mbps']
                    value = f'{speed:.2f} MB/s' if speed is not None else '下载失败'
                    summary = f'{name} · {value}'
            self.update('done', len(results), len(results), '', summary, downloaded=actual_download)
        except engine.Stopped:
            self.update('stopped', self.status['done'], self.status['total'], '', '已停止。已完成的结果已保存。',
                        downloaded=actual_download)
        except engine.SpeedTestError as exc:
            self.update('error', self.status['done'], self.status['total'], '', str(exc))
        except (OSError, ValueError, http.client.HTTPException):
            self.update('error', self.status['done'], self.status['total'], '', '测速组件暂时无法访问本机 Clash。请重试。')
        finally:
            try:
                if actual_download is not None:
                    self.display.remember_batch(profile.scope, len(names), actual_download, self.status)
            except OSError:
                current = self.status
                self.update(current['state'], current['done'], current['total'], '',
                            current['message'] + ' · 本次流量未能保存', downloaded=actual_download)
            finally:
                self.display.clear_active()

    def run_batch(self, core, scope, names):
        if len(names) <= FINAL_GROUP_SIZE:
            return self.run_round(core, scope, names, SMALL_BATCH)

        round_ = SCREEN
        while len(names) > FINAL_GROUP_SIZE:
            results = self.run_round(core, scope, names, round_)
            qualified = [name for name, row in results.items() if row['mbps'] is not None]
            if not qualified:
                return results
            if len(qualified) <= FINAL_GROUP_SIZE:
                names = qualified
                break

            qualified.sort(key=lambda name: (-results[name]['mbps'], name))
            names = qualified[:ceil(len(qualified) * 0.3)]
            number = len(self.rounds) + 1
            size = REFINE.size if number == 2 else 2 * REFINE.size
            round_ = replace(REFINE, label=f'第{number}轮', size=size)

        return self.run_round(core, scope, names, RETEST)

    def run_round(self, core, scope, names, round_):
        start = time.monotonic()
        phase = round_.label
        total = len(names)
        workers = min(round_.workers, total)
        batch_size = workers if round_.grouped else total
        results = {}
        used = 0
        self.update('running', 0, total, '', f'{phase} · {workers} 个节点并发 · 每节点最多 {round_.size / 1e6:g} MB', phase)
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for start_index in range(0, total, batch_size):
                if self.stop.is_set():
                    raise engine.Stopped
                batch = names[start_index:start_index + batch_size]
                pending = {pool.submit(self.sample, core, scope, name, round_): name for name in batch}
                for future in as_completed(pending):
                    name = pending[future]
                    try:
                        row = future.result()
                    except engine.Stopped:
                        continue
                    results[name] = row
                    self.display.result(scope, name, row)
                    used += row['bytes']
                    self.update('running', len(results), total, name, f'{phase} · 测得 {used / 1e6:.1f} MB · {name}', phase)
        if self.stop.is_set():
            raise engine.Stopped
        passed = sum(row['mbps'] is not None for row in results.values())
        self.rounds.append({'phase': phase, 'total': total, 'passed': passed, 'workers': workers,
                            'sample_bytes': round_.size, 'downloaded_bytes': used,
                            'seconds': round(time.monotonic() - start, 2)})
        return results

    def sample(self, core, scope, name, round_):
        if self.stop.is_set():
            raise engine.Stopped
        self.display.testing(scope, name)
        row = {'complete': False, 'mbps': None, 'bytes': 0, 'error': None, 'round': round_.label}
        try:
            sample = core.measure(name, self.stop, round_.size, round_.seconds, minimum_bytes=round_.minimum_bytes)
            row.update(mbps=sample.mb_per_second, complete=sample.complete, bytes=sample.bytes_received)
        except engine.SpeedTestError as exc:
            row['error'] = str(exc)
        row['time'] = datetime.now().astimezone().isoformat(timespec='seconds')
        return row


def handler_for(app):
    port = app.config['port']
    origin = f'http://127.0.0.1:{port}'
    root = '/' + app.config['display']

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def do_GET(self):
            if self.headers.get('Host') != f'127.0.0.1:{port}':
                self.send_error(404)
                return
            if self.path == root + '/nodes.css':
                self.send_data('text/css; charset=utf-8', app.display.stylesheet(origin + root))
            elif self.path == root + '/board.png':
                self.stream_board()
            elif self.path == '/status' and self.authorized():
                status = {**app.status, 'clash_pid': app.clash_pid}
                self.send_data('application/json', json.dumps(status, ensure_ascii=False).encode())
            elif (self.path in {'/card-state', '/click-state'} or self.path.startswith('/click-state?slots=')) and self.authorized():
                state = app.status
                progress = f"{state.get('phase', '')} {state['done']}/{state['total']}" if state['total'] else '准备'
                parts = self.path.partition('=')[2].split(',')[:250]
                indexes = [int(part) for part in parts if len(part) <= 8 and part.isascii() and part.isdecimal()]
                scope, labels, last = app.display.click_labels(None if self.path == '/card-state' else indexes)
                if last:
                    stamp = (last.get('time') or '').replace('T', ' ')[:19]
                    labels.append(f"usage\t上次测速下载 {last['downloaded_bytes'] / 1e6:.1f} MB · {stamp}")
                self.send_data('text/plain; charset=utf-8', '\n'.join([scope, state['state'], progress, *labels]).encode())
            else:
                self.send_error(404)

        def authorized(self):
            auth = self.headers.get('Authorization', '')
            return secrets.compare_digest(auth, 'Bearer ' + app.config['command'])

        def do_POST(self):
            if self.headers.get('Host') != f'127.0.0.1:{port}' or not self.authorized():
                self.send_error(404)
                return
            if self.path in {'/run', '/silent-run', '/selected'}:
                app.run(self.path == '/run', 'selected' if self.path == '/selected' else 'group')
            elif self.path.startswith('/node/'):
                parts = self.path.split('/')
                profile = app.display.profile
                if len(parts) != 4 or not profile or parts[3] != profile.scope:
                    self.send_error(409)
                    return
                slot = parts[2]
                names = app.display.saved['slots']
                if not slot.isascii() or not slot.isdecimal() or len(slot) > 8 or int(slot) >= len(names):
                    self.send_error(404)
                    return
                app.run(False, 'node', node=names[int(slot)], scope=profile.scope)
            elif self.path == '/show':
                app.events.put('show')
            elif self.path == '/stop':
                app.stop.set()
            elif self.path == '/quit':
                app.events.put('quit')
            else:
                self.send_error(404)
                return
            self.send_data('application/json', b'{}')

        def send_data(self, kind, value):
            self.send_response(200)
            self.send_header('Content-Type', kind)
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(value)))
            self.end_headers()
            self.wfile.write(value)

        def stream_board(self):
            self.connection.settimeout(4)
            self.send_response(200)
            self.send_header('Content-Type', 'multipart/x-mixed-replace; boundary=card')
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            try:
                self.wfile.write(b'--card\r\n')
                last_generation = -1
                while not app.quit.is_set():
                    generation, data = app.display.image()
                    header = f'Content-Type: image/png\r\nContent-Length: {len(data)}\r\n\r\n'.encode()
                    self.wfile.write(header + data + b'\r\n--card\r\n')
                    self.wfile.flush()
                    # The next multipart header lets WebView2 commit the first/new frame.
                    wait = 0.3 if generation != last_generation else 18
                    last_generation = generation
                    with app.display.changed:
                        app.display.changed.wait_for(
                            lambda: app.quit.is_set() or app.display.generation != generation, wait)
            except OSError:
                pass

    return Handler


def command(config, action):
    client = http.client.HTTPConnection(engine.LOCALHOST, config['port'], timeout=2)
    try:
        client.request('GET' if action == 'status' else 'POST', '/' + action,
                       headers={'Authorization': 'Bearer ' + config['command']})
        with client.getresponse() as response:
            return json.load(response) if response.status == 200 else None
    except (OSError, ValueError, http.client.HTTPException):
        return None
    finally:
        client.close()


def lifecycle_note(event):
    """Keep local start/stop diagnostics without nodes, auth, or request data."""
    if not getattr(sys, 'frozen', False):
        return
    try:
        log = DATA / 'lifecycle.log'
        if log.exists() and log.stat().st_size >= 65536:
            log.replace(DATA / 'lifecycle.previous.log')
        with log.open('a', encoding='utf-8') as output:
            print(datetime.now().astimezone().isoformat(timespec='seconds'), os.getpid(), event, file=output)
    except OSError:
        pass


def open_click_surface(config, clash_pid):
    base = Path(getattr(sys, '_MEIPASS', Path(__file__).parent))
    binary = base / 'ClashClickSurface.exe'
    if not binary.is_file():
        return None
    process = subprocess.Popen([str(binary), str(os.getpid())], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        with process.stdin as pipe:
            pipe.write(f"{config['port']}\n{config['command']}\n{clash_pid}\n".encode('ascii'))
    except OSError:
        if process.poll() is None:
            process.terminate()
        raise
    return process


class SurfaceSupervisor:
    def __init__(self, config, clash_pid):
        self.config = config
        self.clash_pid = clash_pid
        self.child = None
        self.next_check = 0

    def check(self, now):
        if now < self.next_check:
            return
        self.next_check = now + 1
        if self.child is not None:
            code = self.child.poll()
            if code is None:
                return
            lifecycle_note(f'surface exited ({code}), restarting')
            self.child = None
        self.next_check = now + 4
        try:
            self.child = open_click_surface(self.config, self.clash_pid)
        except OSError:
            lifecycle_note('surface launch failed')
            self.next_check = now + 30

    def close(self):
        if self.child is not None and self.child.poll() is None:
            self.child.terminate()
            self.child.wait(timeout=4)


def desktop(app, server, start_action, owner):
    lifecycle_note(f'start owner={owner.pid} action={start_action}')
    root = tk.Tk()
    root.withdraw()
    root.title(APP_NAME)
    root.minsize(470, 240)
    root.geometry('530x260')
    root.configure(background='#f4f7f8')
    root.protocol('WM_DELETE_WINDOW', root.withdraw)
    font = tkfont.Font(family='Microsoft YaHei UI', size=11)
    style = ttk.Style(root)
    style.configure('TButton', font=font, padding=(12, 7))
    body = tk.Frame(root, background='#f4f7f8', padx=26, pady=22)
    body.pack(fill='both', expand=True)
    tk.Label(body, text=APP_NAME, font=('Microsoft YaHei UI', 18, 'bold'), bg='#f4f7f8',
             fg='#18353a', anchor='w').pack(fill='x')
    status = tk.StringVar(value='')
    tk.Label(body, textvariable=status, font=font, bg='#f4f7f8', fg='#18353a', anchor='w').pack(fill='x', pady=(13, 0))
    progress = ttk.Progressbar(body, mode='determinate')
    progress.pack(fill='x', pady=(7, 0))
    detail = tk.StringVar(value='')
    message = tk.Label(body, textvariable=detail, font=font, bg='#f4f7f8', fg='#35464a',
                       justify='left', anchor='nw', wraplength=462)
    message.pack(fill='both', expand=True, pady=(8, 4))
    root.bind('<Configure>', lambda event: message.configure(wraplength=max(320, root.winfo_width() - 52)))
    actions = tk.Frame(body, bg='#f4f7f8')
    actions.pack(fill='x')
    run = ttk.Button(actions, text='测试当前节点', command=lambda: app.run(False, 'selected'))
    run.pack(side='left')
    stop = ttk.Button(actions, text='停止', command=app.stop.set)
    stop.pack(side='left', padx=(8, 0))
    ttk.Button(actions, text='隐藏到托盘', command=root.withdraw).pack(side='right')
    tk.Label(body, text='5 个及以内一起测。其他按每轮通过的前 30% 逐轮缩小。\n第二轮起每组最多 10 个。* 为限时样本。', font=font,
             justify='left',
             bg='#f4f7f8', fg='#43535e', anchor='w').pack(fill='x', pady=(8, 0))

    tray = pystray.Icon('clash-bandwidth', gauge_icon(), APP_NAME, menu=pystray.Menu(
        pystray.MenuItem('打开测速进度', lambda: app.events.put('show'), default=True),
        pystray.MenuItem('测试当前节点', lambda: app.run(False, 'selected')),
        pystray.MenuItem('测试当前订阅', lambda: app.run(False, 'group')),
        pystray.MenuItem('停止测速', app.stop.set),
        pystray.MenuItem('退出测速组件', lambda: app.events.put('quit')),
    ))
    threading.Thread(target=tray.run, daemon=True).start()
    previous = None

    def tick():
        nonlocal previous
        while not app.events.empty():
            event = app.events.get()
            if event == 'show':
                root.deiconify()
                root.lift()
            if event == 'quit':
                lifecycle_note('owner closed' if owner.finished() else 'quit requested')
                app.quit.set()
                app.stop.set()
                root.destroy()
                return
        if not app.quit.is_set() and not owner.finished():
            surface.check(time.monotonic())
        view = app.status
        if view is not previous:
            previous = view
            total = view['total']
            state = view['state']
            running = state == 'running'
            count = f"{view['done']} / {total}" if total else '等待测速'
            status.set(count)
            progress.configure(maximum=max(1, total), value=view['done'])
            detail.set(view['message'])
            run.configure(state='disabled' if running else 'normal')
            stop.configure(state='normal' if running else 'disabled')
            tray.title = f'{APP_NAME} · {count}'
        root.after(100, tick)

    threading.Thread(target=server.serve_forever, daemon=True).start()
    owner_watcher = threading.Thread(target=windows_clash.watch_owner,
                                     args=(owner, app.quit, lambda: app.events.put('quit')), daemon=True)
    owner_watcher.start()
    app.refresh()
    threading.Thread(target=app.watch, daemon=True).start()
    threading.Thread(target=windows_hotkey.watch_hotkeys,
                     args=(app.quit, lambda selection: app.run(False, selection, toggle=True)), daemon=True).start()
    surface = SurfaceSupervisor(app.config, owner.pid)
    if start_action in {'run', 'silent-run', 'selected'}:
        app.run(start_action == 'run', 'selected' if start_action == 'selected' else 'group')
    elif start_action == 'show':
        app.events.put('show')
    root.after(0, tick)
    try:
        root.mainloop()
    finally:
        app.quit.set()
        app.stop.set()
        surface.close()
        owner_watcher.join(1)
        with app.display.changed:
            app.display.notify()
        server.shutdown()
        server.server_close()
        tray.stop()
        if app.worker:
            app.worker.join(10)
        lifecycle_note('stopped')


def start_for_owner(config, action, owner):
    # A previous instance can still be releasing the port during a Clash restart.
    deadline = time.monotonic() + 16
    while not owner.finished():
        state = command(config, 'status')
        if state is not None:
            if state.get('clash_pid') == owner.pid:
                if action == 'background' or command(config, action) is not None:
                    return
        else:
            try:
                server = ThreadingHTTPServer((engine.LOCALHOST, config['port']), BaseHTTPRequestHandler)
            except OSError:
                pass
            else:
                with server:
                    app = Companion(config, owner.pid)
                    server.RequestHandlerClass = handler_for(app)
                    desktop(app, server, action, owner)
                return
        if time.monotonic() >= deadline:
            break
        time.sleep(0.20)
    if not owner.finished() and action not in {'background', 'silent-run'}:
        import tkinter.messagebox as messagebox
        messagebox.showerror(APP_NAME, '测速组件的本地端口已被占用，请稍后再试。')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--recover-pid', type=int)
    parser.add_argument('action', nargs='?', default='selected',
                        choices=('run', 'background', 'silent-run', 'selected', 'show', 'status', 'stop', 'quit', 'prepare'))
    args = parser.parse_args()
    action = args.action
    config = settings()
    if action == 'prepare':
        return
    if action in {'status', 'stop', 'quit'}:
        sent = command(config, action)
        if sent is not None and action == 'status' and sys.stdout:
            print(json.dumps(sent, ensure_ascii=False))
        return
    owner = windows_clash.find_clash_owner()
    if owner is not None:
        with owner:
            if args.recover_pid is not None:
                if owner.pid != args.recover_pid or action != 'background':
                    return
                lifecycle_note('recovering after unexpected exit')
            start_for_owner(config, action, owner)


if __name__ == '__main__':
    main()

"""Verify that the real listener follows a Windows process lifetime."""

import socket
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep
from unittest.mock import patch, Mock

import companion
import engine
import windows_clash


def verify_owner_exit(config):
    child = subprocess.Popen([sys.executable, '-c', 'import sys; sys.stdin.buffer.read()'],
                             stdin=subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW)
    owner = windows_clash.ProcessLifetime.open(child.pid)
    assert owner is not None
    status_read = []

    def observe():
        try:
            deadline = monotonic() + 8
            while monotonic() < deadline:
                status = companion.command(config, 'status')
                if status is not None:
                    status_read.append(status)
                    return
                sleep(0.10)
        finally:
            child.stdin.close()

    observer = Thread(target=observe, daemon=True)
    with owner:
        observer.start()
        try:
            companion.start_for_owner(config, 'background', owner)
        finally:
            observer.join(9)
            if child.poll() is None:
                child.terminate()
            child.wait(timeout=3)
    assert status_read and status_read[0]['clash_pid'] == child.pid, status_read
    assert companion.command(config, 'status') is None


def main():
    # A missing UI child must be replaced, without starting another test.
    failed, running = Mock(), Mock()
    failed.poll.return_value = 1
    running.poll.return_value = None
    with patch.object(companion, 'open_click_surface', side_effect=[failed, running]) as spawn, patch.object(
            companion, 'lifecycle_note', create=True):
        supervisor = companion.SurfaceSupervisor({}, 100)
        supervisor.check(0)
        supervisor.check(0.1)
        assert spawn.call_count == 1
        supervisor.check(6)
        supervisor.check(12)
        assert spawn.call_count == 2
        supervisor.close()
        running.terminate.assert_called_once()

    with socket.socket() as reservation:
        reservation.bind((engine.LOCALHOST, 0))
        port = reservation.getsockname()[1]
    config = {'port': port, 'display': 'fixture', 'command': 'fixture'}
    with TemporaryDirectory() as folder, patch.multiple(
        companion, RESULTS=Path(folder) / 'results.json', open_click_surface=lambda *_: None,
    ), patch.multiple(engine, cached_node_names=lambda _: [], cached_scopes=lambda _: []), patch.object(
        companion.Companion, 'refresh', lambda self: None,
    ), patch.object(companion.pystray, 'Icon'), patch.object(
        companion.windows_hotkey, 'watch_hotkeys', lambda event, _: event.wait(),
    ):
        verify_owner_exit(config)
        with patch.object(windows_clash, 'find_clash_owner', return_value=None), patch.object(
            companion, 'settings', return_value=config,
        ), patch.object(sys, 'argv', ['ClashBandwidth.exe', 'background']), patch.object(
            companion, 'start_for_owner',
        ) as startup:
            companion.main()
            startup.assert_not_called()
    print('The listener starts with its owner, closes on process exit, and stays off without Clash.')


if __name__ == '__main__':
    main()

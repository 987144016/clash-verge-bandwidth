"""Install the speed display through Clash Verge's theme and startup settings."""

import codecs
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

import yaml

import companion
import windows_clash


TITLE = 'Clash 下载测速安装'
HELPER = 'ClashBandwidth.exe'
STARTUP = 'StartWithClash.bat'
# Clash waits for the script before starting its WebView. Give the stylesheet
# listener a bounded head start without waiting for the proxy core itself.
STARTUP_PS = (
    "$ErrorActionPreference='Stop'; "
    "$exe=Join-Path $env:LOCALAPPDATA 'Programs\\ClashBandwidth\\ClashBandwidth.exe'; "
    "$cfg=Join-Path $env:LOCALAPPDATA 'ClashBandwidth\\settings.json'; "
    "$port=(Get-Content -LiteralPath $cfg -Raw | ConvertFrom-Json).port; "
    "$child=Start-Process -FilePath $exe -ArgumentList background -WindowStyle Hidden -PassThru; "
    "$clock=[Diagnostics.Stopwatch]::StartNew(); "
    "while (!$child.HasExited -and $clock.ElapsedMilliseconds -lt 7000) { "
    "$tcp=New-Object Net.Sockets.TcpClient; "
    "try { if ($tcp.ConnectAsync('127.0.0.1',[int]$port).Wait(200) -and $tcp.Connected) { break } } "
    "catch {} finally { $tcp.Dispose() }; Start-Sleep -Milliseconds 100 }"
)
STARTUP_CONTENT = (
    '@echo off\r\n'
    'setlocal\r\n'
    '"%SystemRoot%\\System32\\WindowsPowerShell\\v1.0\\powershell.exe" '
    f'-NoProfile -NonInteractive -Command "{STARTUP_PS}"\r\n'
).encode('ascii')
SPEED_IMPORT = re.compile(
    r'(?m)^[ \t]*@import[ \t]+url\("http://127\.0\.0\.1:[0-9]+/[0-9a-f]{28}/nodes\.css"\);[ \t]*(?:\r?\n|$)'
)
SHELL_PATH = re.compile(r'[A-Za-z]:\\[\w~.\\-]+')


def popup(text, flags=0x40):
    return ctypes.windll.user32.MessageBoxW(None, text, TITLE, flags | 0x10000)


def with_startup_path(script):
    # The official launcher passes the path as a PowerShell command argument.
    if SHELL_PATH.fullmatch(str(script)):
        return script
    short_path = ctypes.windll.kernel32.GetShortPathNameW
    short_path.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
    short_path.restype = wintypes.DWORD
    name = ctypes.create_unicode_buffer(32768)
    if short_path(str(script.parent), name, len(name)):
        short_script = Path(name.value) / script.name
        if SHELL_PATH.fullmatch(str(short_script)):
            return short_script
    raise ValueError('当前 Windows 用户目录无法提供 Clash 启动脚本所需的路径。')


def theme_for_install(values, script):
    old_script = values.get('startup_script')
    own_scripts = {script.resolve(), script.with_suffix('.ps1').resolve()}
    if old_script and (not isinstance(old_script, str) or Path(old_script).resolve() not in own_scripts):
        raise ValueError('Clash 已有自定义启动脚本，需要先把测速加入原来的启动脚本。')

    theme = values.get('theme_setting')
    if theme is None:
        theme = {}
    if not isinstance(theme, dict):
        raise ValueError('Clash 的主题设置格式无法识别。')
    css = theme.get('css_injection') or ''
    if not isinstance(css, str):
        raise ValueError('Clash 的自定义样式格式无法识别。')
    return theme, css


def update_settings(values, script, config, theme, css):
    css = SPEED_IMPORT.sub('', css)
    injection = f'@import url("http://127.0.0.1:{config["port"]}/{config["display"]}/nodes.css");'
    return {**values, 'startup_script': str(script),
            'theme_setting': {**theme, 'css_injection': injection + ('\n' + css if css else '')}}


def atomic_write(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as pending:
        temporary = Path(pending.name)
        pending.write(data)
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def read_settings(original):
    values = yaml.safe_load(original.decode('utf-8-sig'))
    if not isinstance(values, dict):
        raise ValueError('Clash 的设置文件格式无法识别。')
    return values


def install(verge_file, destination, package):
    original = verge_file.read_bytes()
    values = read_settings(original)
    script = destination / STARTUP
    theme, css = theme_for_install(values, script)
    destination.mkdir(parents=True, exist_ok=True)
    startup_path = with_startup_path(script)
    config = companion.settings()
    if not config.get('port') or not config.get('display') or not config.get('command'):
        raise ValueError('本机已有的测速配置无法读取。')
    updated = update_settings(values, startup_path, config, theme, css)
    edited = yaml.safe_dump(updated, allow_unicode=True, sort_keys=False, width=4096).encode('utf-8')
    if original.startswith(codecs.BOM_UTF8):
        edited = codecs.BOM_UTF8 + edited
    if read_settings(edited) != updated:
        raise ValueError('Clash 设置写入校验失败。')

    backup = destination / 'verge.before-clash-bandwidth.yaml'
    if not backup.exists():
        atomic_write(backup, original)
    atomic_write(destination / HELPER, package.read_bytes())
    atomic_write(script, STARTUP_CONTENT)
    if updated != values:
        if verge_file.read_bytes() != original:
            raise ValueError('Clash 设置刚刚发生了变化。请完全退出 Clash 后再试。')
        atomic_write(verge_file, edited)


def wait_for_clash_exit():
    while (owner := windows_clash.find_clash_owner()) is not None:
        with owner:
            if owner.finished():
                continue
        if popup('请从 Windows 托盘右键退出 Clash Verge，再点「重试」。', 0x35) != 4:
            return False
    return True


def open_setup():
    clash = next((path for path in windows_clash.official_executables() if path.is_file()), None)
    verge_file = companion.CLASH_DATA / 'verge.yaml'
    if clash is None or not verge_file.is_file():
        popup('请先安装并打开一次 Clash Verge Rev，再运行此安装器。', 0x30)
        return
    if popup('把下载测速添加到 Clash Verge 的「代理」页？\n\n'
             '安装后可以一键批量测速，也可以点击单个节点的速度。', 0x24) != 6:
        return
    if not wait_for_clash_exit():
        return
    destination = companion.DATA.parent / 'Programs' / 'ClashBandwidth'
    try:
        install(verge_file, destination, Path(sys.executable))
    except (OSError, ValueError, yaml.YAMLError) as exc:
        popup(f'安装未完成。\n\n{exc}', 0x10)
        return
    if popup('测速已添加到 Clash Verge。\n\n现在打开 Clash Verge？', 0x24) == 6:
        try:
            subprocess.Popen([str(clash)], cwd=clash.parent)
        except OSError:
            popup('测速已安装。请从开始菜单打开 Clash Verge。', 0x30)

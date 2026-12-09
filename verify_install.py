from pathlib import Path
import tempfile
from unittest.mock import patch

import yaml

import companion
import windows_install


with tempfile.TemporaryDirectory(dir=Path.cwd()) as scratch:
    root = Path(scratch)
    verge = root / 'verge.yaml'
    package = root / 'Clash下载测速安装.exe'
    package.write_bytes(b'installer fixture')
    destination = root / 'Programs' / 'ClashBandwidth'
    settings = root / 'data' / 'settings.json'
    original = {
        'startup_script': None,
        'enable_auto_launch': True,
        'enable_system_proxy': True,
        'theme_setting': {'primary_color': '#3f75ee', 'css_injection': 'body { color: #242424; }\n'},
    }
    original_bytes = yaml.safe_dump(original).encode()
    verge.write_bytes(original_bytes)
    with patch.multiple(companion, DATA=settings.parent, SETTINGS=settings):
        windows_install.install(verge, destination, package)
        first = verge.read_bytes()
        edited = windows_install.read_settings(first)
        config = companion.settings()
        script = destination / windows_install.STARTUP
        assert Path(edited['startup_script']).resolve() == script.resolve()
        assert (destination / windows_install.HELPER).read_bytes() == package.read_bytes()
        assert (destination / 'verge.before-clash-bandwidth.yaml').read_bytes() == original_bytes
        assert script.read_bytes() == windows_install.STARTUP_CONTENT
        injection = edited['theme_setting']['css_injection']
        assert injection.startswith(f'@import url("http://127.0.0.1:{config["port"]}/{config["display"]}/nodes.css");\n')
        assert config['command'] not in injection
        assert injection.endswith(original['theme_setting']['css_injection'])
        assert edited['theme_setting']['primary_color'] == original['theme_setting']['primary_color']
        assert {k: v for k, v in edited.items() if k not in ('startup_script', 'theme_setting')} == {
            k: v for k, v in original.items() if k not in ('startup_script', 'theme_setting')
        }

        windows_install.install(verge, destination, package)
        assert verge.read_bytes() == first
        assert companion.settings() == config

        custom = {**original, 'startup_script': str(root / 'custom.ps1')}
        verge.write_text(yaml.safe_dump(custom), encoding='utf-8')
        before = verge.read_bytes()
        try:
            windows_install.install(verge, root / 'other', package)
        except ValueError as exc:
            assert '自定义启动脚本' in str(exc)
        else:
            raise AssertionError('The installer replaced a custom startup script')
        assert verge.read_bytes() == before
        assert not (root / 'other').exists()

print('安装和重复安装均通过，保留原主题与配置，自定义启动脚本冲突时不写入。')

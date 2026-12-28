# Clash Verge 下载测速

在 Windows 版 Clash Verge Rev 的「代理」页里，把实测下载速率显示在节点延迟旁边。点击速度可单测一个节点，「一键测速」可批量测当前订阅。

这是面向 Clash Verge Rev 的非官方扩展，与 Clash Verge Rev、Mihomo 和测速服务提供方没有隶属关系。

## 安装和使用

1. 在 Windows x64 上安装并打开一次 Clash Verge Rev，再下载 [ClashBandwidthSetup.exe](https://github.com/987144016/clash-verge-bandwidth/releases/latest)。
2. 打开安装器。若 Clash 正在运行，从系统托盘右键退出 Clash，再在安装器点「重试」。安装后重新打开 Clash。
3. 进入「代理」页。点击节点旁的速度即可单测，也可以点击页面顶部的「一键测速」。测速中再次点击批量入口可以停止，已完成的记录会保存。

批量测速先筛掉下载失败的节点，每轮按实测速度保留约 30%。第二轮起每组最多 10 个，一轮内各组测完再一起排名。剩余 5 个及以内会一起复测。结果按订阅保存，切回订阅或重启 Clash 后仍能读取。

鼠标停在速度上可查看测量时间和轮次。`*` 表示在时限内取得了部分样本，`!` 表示本次失败，显示上次成功的速度。悬停在「一键测速」可查看上次批量测速的下载量和时间。

## 显示和异常恢复

页面卡片按当前订阅里的节点名称匹配。Clash 保留旧页面、测速组件重新启动后，即使节点编号发生变化，显示和单测也会重新匹配。窗口在后台可见时会降低空闲刷新频率。

测速和按钮分别运行在本机辅助进程中。按钮进程异常退出后由测速组件恢复。已安装的测速组件异常退出时，仍在运行的按钮进程会检查原 Clash 进程，再尝试恢复组件。恢复时不会自动重测。主动退出测速、完全退出 Clash 或同时结束所有辅助进程后不会自动拉起。启动和退出情况可在 `%LOCALAPPDATA%\ClashBandwidth\lifecycle.log` 查看。

在 Microsoft Store 应用或沙盒中开发时，本地数据可能被重定向到应用自己的目录。验证装机效果时请从 Windows 桌面启动，核对 Clash 主题引用的本地地址与该用户测速配置是否一致。不要把配置文件、订阅或本机历史提交到仓库。

## 与 Clash 的兼容性

已验证的客户端是 **Clash Verge Rev v2.5.10**，内核为 **Mihomo v1.19.33**。安装器使用 Clash 的主题注入和启动脚本设置，测速组件随 Clash 启停。官方客户端可以照常更新。升级后如节点卡片或工具栏结构发生变化，需要复验速度显示和点击入口。[Clash 主题注入源码](https://github.com/clash-verge-rev/clash-verge-rev/blob/v2.5.10/src/pages/_layout/hooks/use-custom-theme.ts#L247) · [Clash 启动脚本源码](https://github.com/clash-verge-rev/clash-verge-rev/blob/v2.5.10/src-tauri/src/utils/init.rs#L599)

安装器会保留已有自定义主题内容。若已设置其他启动脚本，安装器会提示先合并启动入口。安装前的 `verge.yaml` 备份位于 `%LOCALAPPDATA%\Programs\ClashBandwidth\verge.before-clash-bandwidth.yaml`。需要恢复时可参考备份，按项还原主题注入和启动脚本。每台电脑的测速配置和结果保存在该机的 `%LOCALAPPDATA%\ClashBandwidth`。

## 从源码构建

在 Windows x64 使用 Python 3.13 和系统 .NET Framework 4 的 C# 编译器。在仓库根目录运行以下命令。

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-build.txt
.\build.ps1 -Python .\.venv\Scripts\python.exe
```

安装器输出到 `dist\ClashBandwidthSetup.exe`。`setup_entry.py` 是打包入口，`windows_install.py` 写入安装配置，`ClashClickSurface.cs` 处理速度值和批量入口的交互，`companion.py` 和 `engine.py` 执行测速并保存结果。

## 验证

安装、订阅隔离、多轮测速和随 Clash 启停可以用测试数据检查。

```powershell
.\.venv\Scripts\python.exe -X utf8 verify_install.py
.\.venv\Scripts\python.exe -X utf8 verify_history.py
.\.venv\Scripts\python.exe -X utf8 verify_stages.py
.\.venv\Scripts\python.exe -X utf8 verify_lifecycle.py
```

实际安装后，从 Clash「代理」页单测一个可用节点，确认速率显示在延迟旁边。退出再打开 Clash，检查记录回填和一键入口。

## 开源许可

本项目采用 MIT License，详见 [LICENSE](LICENSE)。

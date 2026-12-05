---
name: cmake-autorun-cmd-break
description: 排查 Windows 上 CMake 报 compiler is broken 与 The system cannot find the path specified 的注册表 AutoRun 根因。
type: reference
---

# Windows 注册表 AutoRun 破坏 CMake 编译检测

## 典型报错
- 运行 `cmake -G Ninja` 时直接失败，报 `The C compiler is not able to compile a simple test program`、`compiler is broken` 与 `The system cannot find the path specified`。

## 根因与修复
- `HKCU\Software\Microsoft\Command Processor\AutoRun` 残留失效脚本（常见于卸载 conda/clink 后），导致每次子进程调 `cmd.exe /c` 返回非零退出码。
- 运行 `reg query "HKCU\Software\Microsoft\Command Processor"` 清除损坏的 AutoRun 键值即可恢复。

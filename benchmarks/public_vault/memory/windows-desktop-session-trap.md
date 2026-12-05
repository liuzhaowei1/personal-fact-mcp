---
name: windows-desktop-session-trap
description: 解析沙箱化 IDE 后台代理拉起桌面审批弹窗时用户屏幕完全看不见的 OS 桌面隔离根因与 Fail-Fast 防护。
type: reference
---

# 沙箱化 IDE 隐藏 Win32 桌面隔离陷阱

## 故障根因
- 沙箱化的 IDE 后台代理执行命令时，会将子进程隔离在不可见的 Win32 桌面（`WinSta0\exebox-*`），而非用户当前可见的交互桌面 `WinSta0\Default`。
- 在该沙箱内拉起的 Tkinter 桌面审批弹窗实际被绘制在看不见的桌面里，导致用户屏幕毫无反应直至超时。

## 防护方案
- 守护进程启动时主动调用 `GetUserObjectInformationW(GetThreadDesktop(GetCurrentThreadId()), UOI_NAME)` 校验桌面名，非 `Default` 立即报错退出，拒绝静默占坑。

---
name: quicknote-hotkey-utility
description: 解决贴边快捷记事本默认 Alt+Space 与系统菜单热键冲突：改绑 Ctrl+Alt+N 并处理错误码 1409。
type: reference
---

# 贴边快捷记事浮窗（QuickNote）

## 快捷键冲突修复
- 原默认快捷键 `Alt+Space` 与 Windows 系统菜单及启动器冲突，现已统一改为 `Ctrl+Alt+N` 并开启 `MOD_NOREPEAT`。
- 当 `RegisterHotKey` 返回错误码 `1409`（`ERROR_HOTKEY_ALREADY_REGISTERED`）时，自动降级并在托盘气泡提示用户改键。
- 托盘图标构建复用 [[desktop-tray-icon-pipeline]]。

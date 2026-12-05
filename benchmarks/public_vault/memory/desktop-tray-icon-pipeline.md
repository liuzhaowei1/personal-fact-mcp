---
name: desktop-tray-icon-pipeline
description: 从 assets/icons/*.svg 一键生成 16/24/32/48/256px 五尺寸 Windows .ico 图标资源的脚本规范。
type: reference
---

# 桌面浮窗小工具托盘图标统一构建流水线

## 构建规范
- 矢量源文件统一存放在 `assets/icons/*.svg`，外圈预留 2px 安全留白防止任务栏高分屏缩放裁切圆角。
- 运行 `python tools/render_ico.py` 生成 5 档尺寸的 Windows `.ico` 资产，供 [[quicknote-hotkey-utility]] 与 [[netmeter-floating-widget]] 复用。

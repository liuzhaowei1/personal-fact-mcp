---
name: netmeter-floating-widget
description: 每秒轮询系统网卡收发字节计数（CPU <0.3%），仅在网络切换时查询出口 IP 所在城市并缓存 10 分钟。
type: reference
---

# 任务栏网速与出口城市浮窗（NetMeter）

## 轮询与缓存机制
- 每 1 秒读取一次系统网卡上传/下载累计字节数计算实时速率，CPU 占用低于 0.3%。
- 出口城市归属仅在监听到网络接口切换事件时触发查询，并本地缓存 10 分钟，避免频繁调外网接口。
- 图标资产复用 [[desktop-tray-icon-pipeline]]。

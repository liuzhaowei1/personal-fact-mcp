---
name: wsl-network-sleep-recovery
description: 笔记本睡眠唤醒或企业 VPN 切换后 Linux 子系统（WSL2）解析不了域名、连不上外网的快速恢复步骤。
type: reference
---

# WSL2 睡眠唤醒与 VPN 切换后断网恢复

## 典型症状
- Windows 电脑休眠醒来或切换企业 VPN 后，WSL2 Linux 子系统内 `curl` 卡死在 DNS 域名解析或直接连不上网。

## 快速恢复步骤
1. 检查 `/etc/resolv.conf` 是否仍指向已失效的旧 VPN 网卡地址，改为当前活跃虚拟交换机 DNS。
2. 在 Windows 侧执行 `ipconfig /flushdns` 并重连 VPN 分流适配器，优先无损恢复而非强行重启 WSL。
3. 若外网正常唯独本机回环接口报错，请排查 [[proxy-loopback-bypass]]。

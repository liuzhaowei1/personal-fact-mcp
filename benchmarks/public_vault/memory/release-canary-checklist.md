---
name: release-canary-checklist
description: 灰度 5% 观察 15 分钟：5xx 增幅 > +0.2% 或 P99 延迟增幅 > +25% 立即自动回滚。
type: reference
---

# 渐进式灰度发布检查清单

## 放量与回滚阈值
- 5% 灰度流量至少观察 15 分钟；一旦 5xx 错误率增幅超过 **+0.2%** 或 P99 延迟上涨超过 **+25%**，自动触发回滚。
- 放量前需确认 HTTP/2 优雅下线正常（[[http2-goaway-drain]]），再逐步推进至 25% 与 100%。

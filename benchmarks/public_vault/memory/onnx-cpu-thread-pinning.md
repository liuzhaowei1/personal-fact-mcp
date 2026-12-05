---
name: onnx-cpu-thread-pinning
description: 在 WSL2 下将 fastembed/ONNX 线程固定为 threads=4，消除多核过度订阅导致的 4 倍延迟抖动。
type: reference
---

# ONNX Runtime CPU 线程固定优化

## 实测结论
- ONNX 默认按全部逻辑核开启线程，在 WSL2 并发服务场景下会引发严重 futex 竞争，造成 4 倍延迟毛刺。
- 初始化 `TextEmbedding(model_name=..., threads=4)` 固定 4 线程后，单次热编码 P50 稳定在 15–25ms。

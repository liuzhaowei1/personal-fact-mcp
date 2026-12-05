---
name: docker-buildx-cache-mount
description: 利用 BuildKit `--mount=type=cache` 与分层顺序优化，将 CI Docker 镜像构建从 11 分钟压至 95 秒。
type: reference
---

# Docker BuildKit 缓存挂载加速指南

## 加速做法
- 启用 `DOCKER_BUILDKIT=1`，在依赖安装层挂载 `--mount=type=cache,target=/root/.cache/uv` 复用下载缓存。
- 务必先 `COPY pyproject.toml` 和锁文件安装依赖，再拷贝业务源码，防止改一行代码就让整层缓存失效。
- CI 发布流水线安全扫描见 [[ci-secret-scanner-setup]]。

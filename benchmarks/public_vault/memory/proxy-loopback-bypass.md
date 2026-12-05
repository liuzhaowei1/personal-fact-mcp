---
name: proxy-loopback-bypass
description: 解决开启系统代理后 Python/Node 请求 localhost/127.0.0.1 报 502 或连不上的回环绕开配置。
type: reference
---

# 本机回环地址绕开系统代理规范

## 故障根因
- 开启全局代理（`HTTP_PROXY` / `HTTPS_PROXY`）后，Python `urllib`、`httpx` 与 Node `fetch` 会把 `http://127.0.0.1:*` 本机请求错误转发到代理服务器，引发 `502 Bad Gateway` 或 `ECONNREFUSED` 连不上。

## 标准绕开方案
- 显式配置环境变量 `NO_PROXY=127.0.0.1,localhost,::1`，并在本地守护进程代码里使用 `urllib.request.ProxyHandler({})` 强制直连回环。
- 本机端口归属见 [[local-port-governance]]。

#!/usr/bin/env python3
"""Deterministically materialize the zero-PII 48-doc bilingual public benchmark vault and dev/test turn-level gold."""
from __future__ import annotations

import json
from pathlib import Path

BENCH_DIR = Path(__file__).resolve().parent
VAULT_DIR = BENCH_DIR / "public_vault"
MEM_DIR = VAULT_DIR / "memory"


def _write_lf(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    if not normalized.endswith("\n"):
        normalized += "\n"
    path.write_text(normalized, encoding="utf-8", newline="\n")


# 48 synthetic primary documents across 6 domains (zero PII, realistic bilingual ZH+EN engineering facts)
DOCS: list[dict[str, object]] = [
    # --- Domain 1: Behavioral Constraints (⚠️ must=True, 6 docs) ---
    {
        "name": "contract-liability-redline",
        "domain": "Behavioral Constraints",
        "must": True,
        "topic": "招采合同与标书甲方义务红线（严禁给乙方留免责口子）",
        "triggers": ["合同", "标书", "免责条款", "RFP", "liability"],
        "desc": "强制红线：禁止在标书和合同中写入将交付前提甩给甲方的免责条款（如甲方必须提前提供算力或清洗数据集）。",
        "type": "reference",
        "body": """# 招采合同与标书甲方义务红线

## 核心禁令
- 严禁在技术方案、招标文件或合同验收条款中写入「甲方需提前提供 GPU 服务器、合规清洗数据集或云配额作为验收前提」，防止乙方借此逃避交付责任。
- 所有里程碑验收与违约金条款必须直接绑定供应商自身交付物，不得挂钩开放式甲方资源义务。
- 配套对外措辞规范见 [[proposal-neutral-tone]] 与 [[vendor-scorecard-rubric]]。

## 审查清单
- 发现「甲方提供测试环境与标注数据后方可验收」类表述立即标红删改。
- 明确数据主权归甲方所有，并设定清晰的 SLA 违约上限。
""",
    },
    {
        "name": "proposal-neutral-tone",
        "domain": "Behavioral Constraints",
        "must": True,
        "topic": "对外技术方案与招采反馈的中性客观口径规范",
        "triggers": ["方案", "技术方案", "对外反馈", "标书语气", "tone"],
        "desc": "写作风格硬约束：对外技术方案、招采评审反馈必须保持客观中性，禁用宣传词与品牌绑定。",
        "type": "reference",
        "body": """# 对外技术方案中性口径规范

## 措辞要求
- 技术规格书与对外评估反馈只陈述可验证指标（延迟 SLA、容灾 RPO/RTO、开放协议兼容），严禁出现「业界最强」「颠覆性」「遥遥领先」等营销修辞。
- 禁止点名绑定单一商业品牌，同时必须对照 [[contract-liability-redline]] 检查责任边界。
""",
    },
    {
        "name": "local-port-governance",
        "domain": "Behavioral Constraints",
        "must": True,
        "topic": "本机 localhost 开发服务监听端口分配台账",
        "triggers": ["端口", "port", "8795", "9120", "监听端口"],
        "desc": "本机开发端口唯一事实台账，起新服务前必须先查表避免冲突。",
        "type": "reference",
        "body": """# 本机开发端口分配台账

## 已登记端口
- `8795`：个人事实源 MCP Streamable HTTP 服务（仅限 `127.0.0.1`）
- `9120`：本地 Telemetry Collector 链路收集模拟服务
- `9240`：本地向量检索调试面板 UI
- `9410`：内部 OAuth 本地联调桩服务

## 约束规则
- 起任何新的本地 Web/API 服务前，必须先核对本台账并避开已占用端口。
- 若请求 `127.0.0.1` 出现 502 或 ECONNREFUSED，请对照 [[proxy-loopback-bypass]] 排查代理劫持。
""",
    },
    {
        "name": "evidence-before-edit",
        "domain": "Behavioral Constraints",
        "must": True,
        "topic": "先取证后方案、拍板再执行的共用资产修改纪律",
        "triggers": ["重构", "修改规范", "审批流程", "workflow"],
        "desc": "工程作业硬约束：改动任何共用配置或代码前，必须先只读查证据、给出影响范围并获批后执行。",
        "type": "reference",
        "body": """# 先取证再修改作业纪律

## 必经顺序
1. 先只读检查现场文件、日志与行号，禁止凭猜动手。
2. 写明改动范围、风险与回滚路径，获人工拍板后再执行落盘。
3. 严禁静默修改共享 dotfiles 或生产库结构。
""",
    },
    {
        "name": "secret-hygiene-policy",
        "domain": "Behavioral Constraints",
        "must": True,
        "topic": "代码仓库与公开基准的零密钥脱敏铁律",
        "triggers": ["密钥", "token", "secret", "脱敏", "开源发布"],
        "desc": "安全红线：禁止把 API Key、Bearer Token、个人邮箱或真实内网路径提交进 Git 仓库。",
        "type": "reference",
        "body": """# 仓库零密钥与脱敏政策

## 不可突破红线
- 严禁提交 `.env`、`approval.token` 或真实 Bearer Token 到版本库。
- 所有公开评测基准必须使用合成脱敏实体，提交前须跑完自动化密钥与 PII 正则扫描。
- 配套预提交钩子见 [[ci-secret-scanner-setup]]。
""",
    },
    {
        "name": "migration-freeze-rule",
        "domain": "Behavioral Constraints",
        "must": True,
        "topic": "数据库表结构迁移停机窗口与双写删列禁令",
        "triggers": ["数据库迁移", "DDL", "schema", "停机窗口"],
        "desc": "业务高峰期（09:00–21:00）严禁在主库直接执行 DROP COLUMN 或锁表 ALTER TABLE，必须走双写在线迁移。",
        "type": "reference",
        "body": """# 数据库表结构在线迁移与删列禁令

## Expand-and-Contract 规范
- 白天业务高峰期（09:00–21:00）绝对禁止在主库直接执行 `DROP COLUMN` 或锁表 DDL。
- 必须先上线双写代码、后台异步回填数据，确认旧列连续 7 天零读取后，才允许在凌晨窗口清理旧列。
- 账本分片实操案例见 [[ledger-shard-rebalance]]。
""",
    },
    # --- Domain 2: Distributed Systems & Service Mesh (9 docs) ---
    {
        "name": "shard-leader-election",
        "domain": "Distributed Systems",
        "must": False,
        "topic": "Raft 分片选主协议、getShardLeader 租约超时与脑裂防护",
        "triggers": ["getShardLeader", "Raft", "选主", "lease timeout"],
        "desc": "基于 Raft 的分片主节点发现（getShardLeader）、1500ms 租约续期与时钟偏移脑裂防护笔记。",
        "type": "reference",
        "body": """# 分片选主与租约协议（Shard Leader Election）

## 架构要点
- 控制面客户端调用 `getShardLeader(shardId)` 查询元数据环，主节点租约窗口固定为 1500ms。
- 若从节点连续丢失 3 次心跳，`triggerElectionRound()` 递增 term 并通过 fencing token 拦截旧主残留写入，彻底防止脑裂（split-brain）。
- 配套上游重试预算保护见 [[retry-budget-circuit-breaker]]。

## 踩坑记录
- 节点间时钟偏移超过 400ms 会诱发租约误过期，集群节点必须统一启用 chrony 步进同步。
""",
    },
    {
        "name": "retry-budget-circuit-breaker",
        "domain": "Distributed Systems",
        "must": False,
        "topic": "自适应重试预算 RetryBudgetExceeded 与 grpc_deadline_ms 透传",
        "triggers": ["RetryBudgetExceeded", "grpc_deadline_ms", "熔断", "重试风暴"],
        "desc": "通过令牌桶重试预算（上限 15% QPS）和 gRPC 截止时间透传，防止微服务扇出引发级联重试风暴。",
        "type": "reference",
        "body": """# 自适应重试预算与熔断保护

## 核心机制
- 每个上游连接池将重试流量限制在稳态 QPS 的 15% 以内；超出额度立即抛出 `RetryBudgetExceeded` 熔断，严禁无界重试放大故障。
- 跨跳 RPC 必须透传 `grpc_deadline_ms`，一旦调用方预算耗尽，下游立即取消在途任务。
- 协同组件：[[shard-leader-election]] 与 [[http2-goaway-drain]]。

## 调优经验
- 务必设置 `minRetryConcurrency = 10`，保证低流量灰度实例在单次抖动时仍可正常重试恢复。
""",
    },
    {
        "name": "http2-goaway-drain",
        "domain": "Distributed Systems",
        "must": False,
        "topic": "Envoy 代理 HTTP/2 GOAWAY 长连接优雅下线流程",
        "triggers": ["HTTP/2", "GOAWAY", "Envoy", "优雅下线"],
        "desc": "滚动发版期间通过 /readyz 摘流 + HTTP/2 GOAWAY 帧实现长连接零 502 优雅下线。",
        "type": "reference",
        "body": """# HTTP/2 GOAWAY 优雅下线流程

## 摘流顺序
1. 先将 `/readyz` 置为不健康并等待 10 秒让 Envoy 摘除后端端点，再进入连接排空。
2. 服务端下发带 `NO_ERROR` 的 HTTP/2 `GOAWAY` 帧，允许在途 RPC 流自然结束，同时引导新请求建立新连接。
3. C++ gRPC 服务端需配置 `GRPC_ARG_MAX_CONNECTION_AGE_MS=300000`，让扩容后的新副本均匀承接长连接。
- 关联笔记：[[retry-budget-circuit-breaker]] 与 [[cpp-allocator-arena-tuning]]。
""",
    },
    {
        "name": "cpp-allocator-arena-tuning",
        "domain": "Distributed Systems",
        "must": False,
        "topic": "C++ 高并发网关 jemalloc 内存衰减与 Protobuf Arena 调优",
        "triggers": ["C++", "jemalloc", "Protobuf Arena", "内存碎片"],
        "desc": "解决 C++ RPC 网关突发流量后 RSS 降不下来与内存碎片问题：jemalloc decay 与每请求 Arena 分配。",
        "type": "reference",
        "body": """# C++ 网关内存调优（jemalloc & Protobuf Arena）

## 调优参数
- C++ 网关二进制统一链接 `jemalloc`，并设置 `MALLOC_CONF=dirty_decay_ms:5000,muzzy_decay_ms:10000`，消除突发流量后 RSS 居高不下的内存碎片问题。
- 每请求 Protobuf 对象统一分配在 `google::protobuf::Arena` 内，可将 `malloc/free` 锁竞争降低 62%。
- 连接级内存回收见 [[http2-goaway-drain]]。
""",
    },
    {
        "name": "ledger-shard-rebalance",
        "domain": "Distributed Systems",
        "must": False,
        "topic": "账本库零停机分片扩容与双写对账校验手册",
        "triggers": ["分片扩容", "账本", "rebalance", "双写对账"],
        "desc": "金融账本热点分片在线分裂步骤：逻辑复制槽、冻结纪元双写校验 verifyDoubleEntryChecksum 与切流。",
        "type": "reference",
        "body": """# 账本分片在线扩容与双写对账手册

## 实施步骤
- 在源分片与新目标分片间建立逻辑复制槽并启动双写。
- 在冻结纪元边界运行 `verifyDoubleEntryChecksum()` 核对借贷平衡，全部一致后再分批切换路由权重。
- 必须严格遵守 [[migration-freeze-rule]]，并配合 [[outbox-idempotency-keys]] 防消息重放。
""",
    },
    {
        "name": "outbox-idempotency-keys",
        "domain": "Distributed Systems",
        "must": False,
        "topic": "事务发件箱（Outbox）模式与消费端幂等键去重设计",
        "triggers": ["outbox", "幂等键", "idempotency_key", "消息重复"],
        "desc": "同一 ACID 事务落盘业务表与发件箱，消费端利用 72 小时唯一索引幂等键拒绝重复投递。",
        "type": "reference",
        "body": """# 事务发件箱与消费端幂等键去重

## 核心设计
- 业务状态变更与 Outbox 事件表必须在同一个数据库 ACID 事务中原子提交，避免先写库后发 MQ 丢失事件。
- 下游消费端将 `idempotency_key` 存入带唯一索引的去重表并保留 72 小时，安全拦截至少一次投递产生的重复消息。
- 关联上下游：[[ledger-shard-rebalance]] 与 [[kafka-consumer-lag-triage]]。
""",
    },
    {
        "name": "kafka-consumer-lag-triage",
        "domain": "Distributed Systems",
        "must": False,
        "topic": "Kafka 消费积压、rebalance 风暴与 max_poll_interval_ms 调参",
        "triggers": ["Kafka", "消费积压", "max_poll_interval_ms", "rebalance storm"],
        "desc": "排查下游单批处理超时触发 Kafka 消费组反复 rebalance 风暴的调优手册。",
        "type": "reference",
        "body": """# Kafka 消费积压与 Rebalance 风暴排查

## 根因与修复
- 当单批消息处理耗时超过 `max_poll_interval_ms`（默认 300s），Broker 会踢出消费者并触发全组 Stop-the-World rebalance 风暴，导致积压雪球越滚越大。
- 调优手段：将 `max_poll_records` 从 500 降至 64，分配器切换为 `CooperativeStickyAssignor`，并重点盯控 `records-lag-max`。
- 偏移量重置后防重见 [[outbox-idempotency-keys]]。
""",
    },
    {
        "name": "redis-hotkey-local-cache",
        "domain": "Distributed Systems",
        "must": False,
        "topic": "高并发 Redis 热Key 单分片防击穿与进程内本地缓存屏蔽",
        "triggers": ["热Key", "Redis", "本地缓存", "singleflight"],
        "desc": "应对单个缓存键把单分片 CPU 打满：进程内 5 秒短时 LRU 本地缓存 + singleflight 合并回源防击穿。",
        "type": "reference",
        "body": """# Redis 热Key 进程内本地缓存防击穿方案

## 架构设计
- 通过 `redis-cli --hotkeys` 或代理侧 Count-Min Sketch 识别 QPS 超过 2,000 的热点缓存键，防止单个键把单一分片 CPU 打满。
- 在应用进程内加一层 5 秒 TTL 的有界 LRU 本地缓存（上限 4,096 条），外包 `singleflight` 合并并发回源请求，彻底消除缓存失效击穿风暴。
- 仅对可变配置键开启 pub/sub 主动失效通知。
""",
    },
    {
        "name": "opentelemetry-span-sampling",
        "domain": "Distributed Systems",
        "must": False,
        "topic": "OpenTelemetry 尾部链路采样策略（报错与慢请求全量保留）",
        "triggers": ["OpenTelemetry", "链路追踪", "tail sampling", "trace"],
        "desc": "控制链路存储成本：报错与 >500ms 慢请求 100% 保留，健康 2xx 正常请求按 2% 概率降采样。",
        "type": "reference",
        "body": """# OpenTelemetry 尾部采样（Tail Sampling）策略

## 采样保留比例
- 全量存储正常请求成本过高；采用尾部采样策略：凡包含 HTTP 5xx、gRPC 非 OK 状态或耗时 > 500ms 的慢请求 **100% 保留**。
- 健康的 2xx 常规链路按 **2%** 概率采样留存，兼顾排障完整性与存储预算。
- 本地模拟 Collector 监听 `9120` 端口（见 [[local-port-governance]]）。
""",
    },
    # --- Domain 3: Build, Runtime & CI Troubleshooting (9 docs) ---
    {
        "name": "wsl-network-sleep-recovery",
        "domain": "Build & Runtime Troubleshooting",
        "must": False,
        "topic": "电脑休眠唤醒或 VPN 切换后 WSL2 断网与 DNS 恢复手册",
        "triggers": ["WSL网络", "断网恢复", "resolv.conf", "睡眠唤醒"],
        "desc": "笔记本睡眠唤醒或企业 VPN 切换后 Linux 子系统（WSL2）解析不了域名、连不上外网的快速恢复步骤。",
        "type": "reference",
        "body": """# WSL2 睡眠唤醒与 VPN 切换后断网恢复

## 典型症状
- Windows 电脑休眠醒来或切换企业 VPN 后，WSL2 Linux 子系统内 `curl` 卡死在 DNS 域名解析或直接连不上网。

## 快速恢复步骤
1. 检查 `/etc/resolv.conf` 是否仍指向已失效的旧 VPN 网卡地址，改为当前活跃虚拟交换机 DNS。
2. 在 Windows 侧执行 `ipconfig /flushdns` 并重连 VPN 分流适配器，优先无损恢复而非强行重启 WSL。
3. 若外网正常唯独本机回环接口报错，请排查 [[proxy-loopback-bypass]]。
""",
    },
    {
        "name": "proxy-loopback-bypass",
        "domain": "Build & Runtime Troubleshooting",
        "must": False,
        "topic": "全局 HTTP 代理劫持本机 127.0.0.1 回环接口的绕开方案",
        "triggers": ["ECONNREFUSED", "NO_PROXY", "本地代理", "502 Bad Gateway"],
        "desc": "解决开启系统代理后 Python/Node 请求 localhost/127.0.0.1 报 502 或连不上的回环绕开配置。",
        "type": "reference",
        "body": """# 本机回环地址绕开系统代理规范

## 故障根因
- 开启全局代理（`HTTP_PROXY` / `HTTPS_PROXY`）后，Python `urllib`、`httpx` 与 Node `fetch` 会把 `http://127.0.0.1:*` 本机请求错误转发到代理服务器，引发 `502 Bad Gateway` 或 `ECONNREFUSED` 连不上。

## 标准绕开方案
- 显式配置环境变量 `NO_PROXY=127.0.0.1,localhost,::1`，并在本地守护进程代码里使用 `urllib.request.ProxyHandler({})` 强制直连回环。
- 本机端口归属见 [[local-port-governance]]。
""",
    },
    {
        "name": "docker-buildx-cache-mount",
        "domain": "Build & Runtime Troubleshooting",
        "must": False,
        "topic": "Docker BuildKit 缓存挂载与多阶段镜像构建加速实践",
        "triggers": ["Docker镜像", "BuildKit", "缓存挂载", "镜像构建慢"],
        "desc": "利用 BuildKit `--mount=type=cache` 与分层顺序优化，将 CI Docker 镜像构建从 11 分钟压至 95 秒。",
        "type": "reference",
        "body": """# Docker BuildKit 缓存挂载加速指南

## 加速做法
- 启用 `DOCKER_BUILDKIT=1`，在依赖安装层挂载 `--mount=type=cache,target=/root/.cache/uv` 复用下载缓存。
- 务必先 `COPY pyproject.toml` 和锁文件安装依赖，再拷贝业务源码，防止改一行代码就让整层缓存失效。
- CI 发布流水线安全扫描见 [[ci-secret-scanner-setup]]。
""",
    },
    {
        "name": "ci-secret-scanner-setup",
        "domain": "Build & Runtime Troubleshooting",
        "must": False,
        "topic": "本地 pre-commit 与 CI gitleaks 密钥熵值扫描配置",
        "triggers": ["gitleaks", "pre-commit", "密钥扫描", "CI安全检查"],
        "desc": "在本地预提交钩子和 PR 流水线自动运行 gitleaks，阻断任何疑似真实密钥合入主干。",
        "type": "reference",
        "body": """# CI 与本地 gitleaks 密钥扫描配置

## 配置要点
- 本地 `.git/hooks/pre-commit` 执行 `gitleaks protect --staged`，PR 阶段运行全量 `gitleaks detect`。
- 仅允许对使用明确假前缀（如 `tok_test_*`）的单元测试夹具配置白名单。
- 落实 [[secret-hygiene-policy]] 的自动化防线。
""",
    },
    {
        "name": "cmake-autorun-cmd-break",
        "domain": "Build & Runtime Troubleshooting",
        "must": False,
        "topic": "Windows 注册表 AutoRun 导致 CMake/Ninja 编译报 compiler is broken",
        "triggers": ["compiler is broken", "AutoRun", "cmake", "The system cannot find the path specified"],
        "desc": "排查 Windows 上 CMake 报 compiler is broken 与 The system cannot find the path specified 的注册表 AutoRun 根因。",
        "type": "reference",
        "body": """# Windows 注册表 AutoRun 破坏 CMake 编译检测

## 典型报错
- 运行 `cmake -G Ninja` 时直接失败，报 `The C compiler is not able to compile a simple test program`、`compiler is broken` 与 `The system cannot find the path specified`。

## 根因与修复
- `HKCU\\Software\\Microsoft\\Command Processor\\AutoRun` 残留失效脚本（常见于卸载 conda/clink 后），导致每次子进程调 `cmd.exe /c` 返回非零退出码。
- 运行 `reg query "HKCU\\Software\\Microsoft\\Command Processor"` 清除损坏的 AutoRun 键值即可恢复。
""",
    },
    {
        "name": "nodejs-esm-cjs-interop",
        "domain": "Build & Runtime Troubleshooting",
        "must": False,
        "topic": "Node.js ERR_REQUIRE_ESM 与 ESM/CommonJS 双入口兼容方案",
        "triggers": ["Node.js", "ERR_REQUIRE_ESM", "ESM", "exports"],
        "desc": "解决 TypeScript/Node.js 混合工程中 CJS 加载纯 ESM 依赖抛出 ERR_REQUIRE_ESM 的配置规范。",
        "type": "reference",
        "body": """# Node.js ESM / CJS 互操作排障

## 修复方式
- CommonJS 产物 `require()` 纯 ESM 包会直接抛出 `ERR_REQUIRE_ESM`。
- 在 `package.json` 的 `exports` 字段显式声明 `"import"` 与 `"require"` 条件入口，并在 `tsconfig.json` 将 `moduleResolution` 设为 `NodeNext`。
""",
    },
    {
        "name": "python-uv-venv-isolation",
        "domain": "Build & Runtime Troubleshooting",
        "must": False,
        "topic": "Python uv 虚拟环境隔离与依赖主版本锁定规范",
        "triggers": ["uv", "venv", "wheelhouse", "依赖锁定"],
        "desc": "使用 uv 创建项目独立 .venv 并锁定 SDK 主版本区间（如 mcp>=2.0.0,<3.0.0）的标准命令。",
        "type": "reference",
        "body": """# Python uv 虚拟环境隔离规范

## 标准命令
- 使用 `uv venv .venv --python 3.12` 建立项目专属隔离环境，通过 `uv pip install -e ".[dev]"` 安装可编辑包与测试依赖。
- 关键上游 SDK 必须锁定主版本区间（如 `mcp>=2.0.0,<3.0.0`），避免上游破坏性升级导致工具签名失效。
""",
    },
    {
        "name": "onnx-cpu-thread-pinning",
        "domain": "Build & Runtime Troubleshooting",
        "must": False,
        "topic": "ONNX Runtime CPU 线程数固定防止 WSL 推理抖动",
        "triggers": ["ONNX", "fastembed", "线程抖动", "CPU推理慢"],
        "desc": "在 WSL2 下将 fastembed/ONNX 线程固定为 threads=4，消除多核过度订阅导致的 4 倍延迟抖动。",
        "type": "reference",
        "body": """# ONNX Runtime CPU 线程固定优化

## 实测结论
- ONNX 默认按全部逻辑核开启线程，在 WSL2 并发服务场景下会引发严重 futex 竞争，造成 4 倍延迟毛刺。
- 初始化 `TextEmbedding(model_name=..., threads=4)` 固定 4 线程后，单次热编码 P50 稳定在 15–25ms。
""",
    },
    {
        "name": "windows-desktop-session-trap",
        "domain": "Build & Runtime Troubleshooting",
        "must": False,
        "topic": "沙箱化 IDE 代理在隐藏 Win32 桌面（WinSta0\\exebox）导致弹窗不可见陷阱",
        "triggers": ["WinSta0", "exebox", "弹窗看不见", "GetThreadDesktop"],
        "desc": "解析沙箱化 IDE 后台代理拉起桌面审批弹窗时用户屏幕完全看不见的 OS 桌面隔离根因与 Fail-Fast 防护。",
        "type": "reference",
        "body": """# 沙箱化 IDE 隐藏 Win32 桌面隔离陷阱

## 故障根因
- 沙箱化的 IDE 后台代理执行命令时，会将子进程隔离在不可见的 Win32 桌面（`WinSta0\\exebox-*`），而非用户当前可见的交互桌面 `WinSta0\\Default`。
- 在该沙箱内拉起的 Tkinter 桌面审批弹窗实际被绘制在看不见的桌面里，导致用户屏幕毫无反应直至超时。

## 防护方案
- 守护进程启动时主动调用 `GetUserObjectInformationW(GetThreadDesktop(GetCurrentThreadId()), UOI_NAME)` 校验桌面名，非 `Default` 立即报错退出，拒绝静默占坑。
""",
    },
    # --- Domain 4: Data Pipelines & Search Engineering (8 docs) ---
    {
        "name": "hybrid-retrieval-fusion",
        "domain": "Data & Search Engineering",
        "must": False,
        "topic": "三通道混合检索融合架构（Trigger + BM25 + 本地 ONNX 向量 + RRF）",
        "triggers": ["混合检索", "RRF", "BM25", "召回融合"],
        "desc": "代码驱动的三通道确定性混合检索设计：精确触发词、切块 BM25、本地 CPU ONNX 语义向量与 1-hop 图谱增益。",
        "type": "reference",
        "body": """# 三通道混合检索融合架构

## 检索通道
1. 索引元数据精确触发词通道（带短泛词区分度降权）。
2. 切块级 BM25Okapi 词法通道（配合规模无关饱和归一化）。
3. 本地 CPU ONNX 稠密语义通道（`BAAI/bge-small-zh-v1.5`）。
- 关联核心设计：[[asymmetric-gating-policy]] 与 [[wikilink-graph-expansion]]。
""",
    },
    {
        "name": "asymmetric-gating-policy",
        "domain": "Data & Search Engineering",
        "must": False,
        "topic": "非对称门控策略：强触发直通与零触发三条救回分支",
        "triggers": ["非对称门控", "双通道共证", "pure_dense_rescue", "误召回"],
        "desc": "在零相关轮次高静默与口语改写高召回之间取得平衡的显式门控分支设计。",
        "type": "reference",
        "body": """# 非对称门控策略

## Precise 模式零触发三条显式分支
1. `zero_trig_co_verified`：词法 BM25 与稠密语义双通道共证（`s_b >= 0.14 and s_d >= 0.36`）。
2. `zero_trig_pure_dense_rescue`：可开关、可归因的高置信纯语义救回分支（`s_d >= 0.54`）。
3. `zero_trig_graph_followup`：活跃会话种子的 1-hop 邻接追问分支。
- 上层架构见 [[hybrid-retrieval-fusion]]。
""",
    },
    {
        "name": "wikilink-graph-expansion",
        "domain": "Data & Search Engineering",
        "must": False,
        "topic": "1-hop [[wikilink]] 知识图谱扩展、种子 TTL 衰减与短换题隔离",
        "triggers": ["知识图谱", "wikilink", "1-hop", "种子衰减"],
        "desc": "基于 Markdown 裸 wikilink 的确定性 1-hop 图谱扩展，配合轮次 TTL 过期与短换题隔离。",
        "type": "reference",
        "body": """# 1-hop Wikilink 图谱扩展与种子衰减

## 运行规则
- `precise` 与 `panoramic` 两种模式均严格执行 **1-hop** 邻接扩展（仅增益系数 `gamma` 与字符预算不同）。
- 会话种子记录来源轮次，连续静默超过 `seed_ttl_turns = 2` 轮自动失效；遇到强触发新主题短问时主动清空旧种子影响，防止跨题误拉邻居。
- 关联文档：[[hybrid-retrieval-fusion]] 与 [[turn-level-eval-methodology]]。
""",
    },
    {
        "name": "turn-level-eval-methodology",
        "domain": "Data & Search Engineering",
        "must": False,
        "topic": "论文级逐轮及时召回、严格静默率与配对 Bootstrap 置信区间方法",
        "triggers": ["逐轮评测", "Bootstrap", "消融实验", "timely recall"],
        "desc": "区分按时召回（first_needed_turn..latest_useful_turn）、严格/宽容精确率与单组件消融置信区间的学术评测口径。",
        "type": "reference",
        "body": """# 论文级逐轮评测与 Bootstrap 置信区间方法

## 核心指标口径
- **逐轮按时召回（Timely Recall）**：必需文档必须在 `[first_needed_turn, latest_useful_turn]` 窗口内送达才记命中，杜绝最后一轮补召回掩盖延迟问题。
- **严格零相关静默率**：仅在 `essential` 与 `acceptable` 均为空的严格零相关轮次统计。
- **统计显著性**：按会话成对 Bootstrap（`B=2,000`）报告单组件消融的 95% 置信区间。
- 关联设计：[[wikilink-graph-expansion]]。
""",
    },
    {
        "name": "parquet-compaction-job",
        "domain": "Data & Search Engineering",
        "must": False,
        "topic": "夜间 Apache Iceberg / Parquet 小文件合并与排序块作业",
        "triggers": ["Parquet", "Iceberg", "小文件合并", "compaction"],
        "desc": "凌晨 02:30 合并流式写入产生的 5MB 小文件为 256MB 按 (tenant_id, event_ts) 排序的 Parquet 块。",
        "type": "reference",
        "body": """# 夜间 Apache Iceberg / Parquet 小文件合并作业

## 调度与参数
- 每日 02:30 UTC 对 2 小时前的分区执行合并，目标块大小 256MB，按 `(tenant_id, event_ts)` 排序。
- 将 90 天回溯查询的 Trino 计划阶段耗时从 18 秒压至 1.4 秒。
- 下游新鲜度告警监控见 [[warehouse-sla-monitoring]]。
""",
    },
    {
        "name": "warehouse-sla-monitoring",
        "domain": "Data & Search Engineering",
        "must": False,
        "topic": "数仓表产出新鲜度 SLA 告警与血缘归属监控",
        "triggers": ["数仓SLA", "数据延迟告警", "freshness", "血缘"],
        "desc": "跟踪核心财务与经营宽表每日 06:00 产出截止线，超时按血缘责任人自动触发 P2 告警。",
        "type": "reference",
        "body": """# 数仓产出新鲜度 SLA 告警监控

## 违约阈值
- Tier-1 核心宽表必须在当地时间 **06:00** 前完成产出，超时即算违约并向数仓值班触发 P2 告警。
- 上游 Parquet 文件布局优化见 [[parquet-compaction-job]]。
""",
    },
    {
        "name": "vector-cache-v2-format",
        "domain": "Data & Search Engineering",
        "must": False,
        "topic": "代际版本化原子 NPZ 与 manifest 向量缓存契约（v2）",
        "triggers": ["向量缓存", "manifest.json", "chunks_sha256", "热加载"],
        "desc": "按 chunks_sha256（含 INDEX 元数据）校验增量缓存，通过 fsync + os.replace 原子切换代际文件保证冷暖一致。",
        "type": "reference",
        "body": """# 向量缓存 v2 原子持久化格式

## 契约细节
- 每篇文档计算有序切块全文（含 INDEX 主题与触发词）的 `chunks_sha256`，仅改 INDEX 也能精确失效旧向量。
- 新一代缓存先写入 `vectors.<gen>.npz` 并 `fsync` + `os.replace`，再原子替换 `manifest.json`，崩溃时零撕裂读。
""",
    },
    {
        "name": "cdc-debezium-snapshot",
        "domain": "Data & Search Engineering",
        "must": False,
        "topic": "Debezium PostgreSQL 增量快照与 WAL 磁盘膨胀防护",
        "triggers": ["Debezium", "CDC", "WAL膨胀", "incremental snapshot"],
        "desc": "设置 max_slot_wal_keep_size=20GB 防止 CDC 断连撑爆磁盘，大表回填改用信号表增量快照。",
        "type": "reference",
        "body": """# Debezium CDC 增量快照与 WAL 膨胀防护

## 关键护栏
- PostgreSQL 主库强制配置 `max_slot_wal_keep_size = 20GB`，防止失效复制槽无限堆积 WAL 日志撑爆根盘。
- 超过 5,000 万行的大表回填必须通过信号表执行增量快照，严禁锁表全量导出。
""",
    },
    # --- Domain 5: Product Specs & Operations (8 docs) ---
    {
        "name": "vendor-scorecard-rubric",
        "domain": "Product Specs & Operations",
        "must": False,
        "topic": "供应商投标方案量化打分权重表与评估维度",
        "triggers": ["评分标准", "供应商评估", "scorecard", "招采评审"],
        "desc": "招采 100 分量化评估体系：架构开放性 35%、安全治理 25%、可验证案例 20%、三年 TCO 20%。",
        "type": "reference",
        "body": """# 供应商投标方案量化评分标准

## 权重分配（总分 100）
- 架构适配与开放接口合规：35%
- 安全审计与数据主权治理：25%
- 可验证生产落地案例：20%
- 三年总拥有成本（TCO）：20%

## 对外反馈要求
- 评审反馈须严格区分一票否决红线（[[contract-liability-redline]]）与可整改工程差距，措辞遵守 [[proposal-neutral-tone]]。
""",
    },
    {
        "name": "weekly-status-template",
        "domain": "Product Specs & Operations",
        "must": False,
        "topic": "工程周报三段式模板与个人思考写作要求",
        "triggers": ["周报", "个人思考", "进展汇报", "weekly report"],
        "desc": "周报结构规范：结果导向产出、活跃风险阻塞、跨项目提炼的个人思考（杜绝流水账）。",
        "type": "reference",
        "body": """# 工程周报模板与个人思考规范

## 三段结构
1. **已交付结果**：写量化里程碑与验证结论，严禁罗列「开了会/改了文档」类流水账。
2. **风险与阻塞**：写明责任人与缓解时间点。
3. **个人思考**：1–2 段跨项目共性方法论提炼，不复述任务清单。
""",
    },
    {
        "name": "incident-postmortem-guide",
        "domain": "Product Specs & Operations",
        "must": False,
        "topic": "SEV-1/SEV-2 故障无指责复盘报告模板与 5-Whys 清单",
        "triggers": ["故障复盘", "postmortem", "SEV-1", "根因分析"],
        "desc": "线上事故复盘必含精确时间线（TTD/TTR）、系统性根因分析与带截止日的预防性改进行动。",
        "type": "reference",
        "body": """# 无指责故障复盘报告指南

## 必含章节
- 精确到分钟的 UTC+8 时间线（发现 TTD、止损、彻底恢复 TTR）。
- 系统性根因与防线缺口（对事不对人，禁止追责个人失误）。
- 可验证的改进 Action Item 与回归测试。
- 事故发生初期的响应与升级标准见 [[oncall-escalation-matrix]]。
""",
    },
    {
        "name": "oncall-escalation-matrix",
        "domain": "Product Specs & Operations",
        "must": False,
        "topic": "值班故障响应 SLA、5 分钟认领与拉通升级机制",
        "triggers": ["值班响应", "escalation", "PagerDuty", "告警升级"],
        "desc": "定义 SEV-1（5 分钟认领、10 分钟拉桥）与 SEV-2（15 分钟认领）的值班告警升级矩阵。",
        "type": "reference",
        "body": """# 值班响应与故障升级矩阵

## 响应时限（SLA）
- **SEV-1（影响客户可用性）**：主值班 **5 分钟**内认领告警，**10 分钟**内拉通应急语音桥，每 30 分钟同步一次进展。
- **SEV-2（非核心链路降级）**：**15 分钟**内认领，恢复后 48 小时内按 [[incident-postmortem-guide]] 输出复盘。
""",
    },
    {
        "name": "release-canary-checklist",
        "domain": "Product Specs & Operations",
        "must": False,
        "topic": "渐进式 5% -> 25% -> 100% 灰度发布与自动回滚门禁",
        "triggers": ["灰度发布", "canary", "回滚条件", "发布检查"],
        "desc": "灰度 5% 观察 15 分钟：5xx 增幅 > +0.2% 或 P99 延迟增幅 > +25% 立即自动回滚。",
        "type": "reference",
        "body": """# 渐进式灰度发布检查清单

## 放量与回滚阈值
- 5% 灰度流量至少观察 15 分钟；一旦 5xx 错误率增幅超过 **+0.2%** 或 P99 延迟上涨超过 **+25%**，自动触发回滚。
- 放量前需确认 HTTP/2 优雅下线正常（[[http2-goaway-drain]]），再逐步推进至 25% 与 100%。
""",
    },
    {
        "name": "api-versioning-deprecation",
        "domain": "Product Specs & Operations",
        "must": False,
        "topic": "REST/MCP 接口向后兼容策略与 90 天 Sunset 弃用响应头",
        "triggers": ["接口兼容", "Sunset", "API弃用", "版本演进"],
        "desc": "新增可选字段免升大版本；下线旧字段必须至少提前 90 天返回 Deprecation 与 Sunset 响应头。",
        "type": "reference",
        "body": """# 接口版本兼容与弃用下线策略

## 规则
- 纯增量可选字段无需升级大版本号。
- 任何字段删除或语义破坏性变更，必须至少提前 **90 天**在响应中挂出 `Deprecation` 与 `Sunset` HTTP 头，并通知调用方迁移。
""",
    },
    {
        "name": "design-doc-rfc-process",
        "domain": "Product Specs & Operations",
        "must": False,
        "topic": "轻量级 2 页工程 RFC 技术设计文档评审与必写章节",
        "triggers": ["RFC", "架构评审", "技术设计文档", "ADR"],
        "desc": "编码前先写 2 页轻量 RFC：问题与非目标、架构与被否方案、安全与故障模式、可观测与验收标准。",
        "type": "reference",
        "body": """# 轻量级工程 RFC 技术评审流程

## 必写四章节
1. 问题定义与明确非目标（Non-Goals）
2. 拟采用架构及被否决的备选方案对比
3. 安全威胁模型、故障模式与回滚方案
4. 可观测指标与可自动化验收判据
""",
    },
    {
        "name": "customer-sla-credit-tiers",
        "domain": "Product Specs & Operations",
        "must": False,
        "topic": "企业版 99.95% 可用性 SLA 承诺与服务费赔付梯度",
        "triggers": ["可用性SLA", "99.95%", "赔付梯度", "service credit"],
        "desc": "按月度实际可用性阶梯赔付：99.0%–99.95% 赔 10%，95.0%–99.0% 赔 25%，低于 95.0% 赔 50%。",
        "type": "reference",
        "body": """# 企业版 99.95% 可用性 SLA 赔付梯度

## 月度赔付阶梯
- 月可用率 99.0%–99.95%：抵扣当月服务费 **10%**（9 折结算）。
- 月可用率 95.0%–99.0%：抵扣当月服务费 **25%**。
- 月可用率低于 95.0%：抵扣当月服务费 **50%**。
""",
    },
    # --- Domain 6: Engineering Tooling & Long Reference Notes (8 docs, incl. 2 long >15K docs for P2-5) ---
    {
        "name": "desktop-tray-icon-pipeline",
        "domain": "Engineering Tooling",
        "must": False,
        "topic": "桌面浮窗小工具托盘图标 SVG 转多尺寸 ICO 统一构建流水线",
        "triggers": ["托盘图标", "ICO生成", "SVG", "desktop utility"],
        "desc": "从 assets/icons/*.svg 一键生成 16/24/32/48/256px 五尺寸 Windows .ico 图标资源的脚本规范。",
        "type": "reference",
        "body": """# 桌面浮窗小工具托盘图标统一构建流水线

## 构建规范
- 矢量源文件统一存放在 `assets/icons/*.svg`，外圈预留 2px 安全留白防止任务栏高分屏缩放裁切圆角。
- 运行 `python tools/render_ico.py` 生成 5 档尺寸的 Windows `.ico` 资产，供 [[quicknote-hotkey-utility]] 与 [[netmeter-floating-widget]] 复用。
""",
    },
    {
        "name": "quicknote-hotkey-utility",
        "domain": "Engineering Tooling",
        "must": False,
        "topic": "贴边快捷记事浮窗与 Win32 全局热键冲突修复记录",
        "triggers": ["快捷记事浮窗", "热键冲突", "RegisterHotKey", "quicknote"],
        "desc": "解决贴边快捷记事本默认 Alt+Space 与系统菜单热键冲突：改绑 Ctrl+Alt+N 并处理错误码 1409。",
        "type": "reference",
        "body": """# 贴边快捷记事浮窗（QuickNote）

## 快捷键冲突修复
- 原默认快捷键 `Alt+Space` 与 Windows 系统菜单及启动器冲突，现已统一改为 `Ctrl+Alt+N` 并开启 `MOD_NOREPEAT`。
- 当 `RegisterHotKey` 返回错误码 `1409`（`ERROR_HOTKEY_ALREADY_REGISTERED`）时，自动降级并在托盘气泡提示用户改键。
- 托盘图标构建复用 [[desktop-tray-icon-pipeline]]。
""",
    },
    {
        "name": "netmeter-floating-widget",
        "domain": "Engineering Tooling",
        "must": False,
        "topic": "任务栏实时网速与出口城市监测贴边小浮窗设计",
        "triggers": ["网速浮窗", "出口城市", "netmeter", "带宽监控"],
        "desc": "每秒轮询系统网卡收发字节计数（CPU <0.3%），仅在网络切换时查询出口 IP 所在城市并缓存 10 分钟。",
        "type": "reference",
        "body": """# 任务栏网速与出口城市浮窗（NetMeter）

## 轮询与缓存机制
- 每 1 秒读取一次系统网卡上传/下载累计字节数计算实时速率，CPU 占用低于 0.3%。
- 出口城市归属仅在监听到网络接口切换事件时触发查询，并本地缓存 10 分钟，避免频繁调外网接口。
- 图标资产复用 [[desktop-tray-icon-pipeline]]。
""",
    },
    {
        "name": "docx-comment-safe-editor",
        "domain": "Engineering Tooling",
        "must": False,
        "topic": "用 python-docx 批量修改 Word 文档同时完整保留审阅批注的空 run 避坑",
        "triggers": ["docx批注", "空run", "python-docx", "Word注释保留"],
        "desc": "避免直接赋值 paragraph.text 清空 w:commentRangeStart 审阅批注：原地改写首个非空 w:t run 并置空其余 run。",
        "type": "reference",
        "body": """# 代码修改 Word（.docx）保留审阅批注规范

## 空 Run 避坑要点
- 在 `python-docx` 中直接执行 `paragraph.text = new_text` 会暴力清空段落内所有 XML 子节点，顺带把 `w:commentRangeStart` 与 `w:commentReference` 审阅批注全部抹掉！
- 正确做法：原地定位第一个非空 `w:t` run 写入新文本，将其余 `w:t` run 置空字符串，绝不删除批注锚点节点。
""",
    },
    {
        "name": "audio-script-segmenter",
        "domain": "Engineering Tooling",
        "must": False,
        "topic": "长技术书稿按句末边界切分为 180–260 字自然口播朗读段规则",
        "triggers": ["朗读切分", "有声书脚本", "TTS分段", "narration"],
        "desc": "将长技术书稿拆分为每段 180–260 字的语音合成口播稿，严格按段落/句末标点切分并清理反引号。",
        "type": "reference",
        "body": """# 长技术书稿口播朗读切分规则

## 分段规范
- 每段口播目标长度控制在 **180–260 个汉字**，严格在段落换行或句号/问号等句末标点处断开，严禁在短语中间硬切。
- 送入语音合成前先剔除 Markdown 反引号并将英文缩写展开为口语读法，再交由 [[tts-voice-quota-guide]] 合成配音。
""",
    },
    {
        "name": "tts-voice-quota-guide",
        "domain": "Engineering Tooling",
        "must": False,
        "topic": "云端 TTS 音色选择、配音额度与 ffmpeg 去呼吸伪影命令",
        "triggers": ["配音额度", "音色选择", "TTS", "去伪影"],
        "desc": "白板讲解视频选用 zh-cn-lecturer-05（1.05 倍速），并用 ffmpeg highpass + loudnorm 消除合成气口伪影。",
        "type": "reference",
        "body": """# 云端 TTS 音色选择与去伪影工艺

## 音色与后处理
- 白板课堂视频统一选用神经音色 `zh-cn-lecturer-05`（1.05 倍速），吐字清晰稳定。
- 合成音频统一过 `ffmpeg -af "highpass=f=80,loudnorm=I=-16:TP=-1.5"` 滤除低频呼吸声与电子伪影并拉平响度。
- 上游文本切分规范见 [[audio-script-segmenter]]。
""",
    },
    {
        "name": "cloud-networking-mega-handbook",
        "domain": "Engineering Tooling",
        "must": False,
        "topic": "超长多区域 VPC 子网、BGP 对等与 SPIFFE mTLS 证书轮换全景手册",
        "triggers": ["BGP对等", "mTLS证书轮换", "VPC子网", "mega handbook"],
        "desc": "超过 15,000 字符的云网络全景参考手册，专门用于验收超预算长文的命中证据节摘录与分层大纲交付。",
        "type": "reference",
        "body": (
            "# 云网络全景参考手册（Cloud Networking Mega Handbook）\n\n"
            + "## Section 1: VPC CIDR 子网规划与地址隔离\n"
            + ("每个区域分配独立 /16 VPC 网段，按 /20 公网入口、/19 业务计算与 /22 数据库子网隔离，跨环境杜绝 RFC1918 网段重叠。\n" * 55)
            + "\n## Section 2: BGP 路由反射与 Anycast 对等接入\n"
            + ("边缘节点通过 eBGP 广播 /24 前缀并配置 MED 优先级与 BFD 300ms 快速探活，光纤中断可在 1 秒内无感收敛切换。\n" * 55)
            + "\n## Section 3: 零中断 mTLS 证书轮换（SPIFFE 双根信任包）\n"
            + "在服务网格内轮换 mTLS 根证书（CA）时，必须先向所有 Envoy Sidecar 下发双根信任包（`old_root + new_root`）并至少稳定运行 24 小时，然后再签发由 `new_root` 签名的叶节点 SVID 证书。"
            + "确认全命名空间 `ssl.handshake_failure` 指标连续归零后，再从 SPIRE 信任域移除 `old_root`，实现零中断平滑切换。\n"
            + ("SPIRE Workload Agent 通过本地 Unix Socket 自动轮换 1 小时短效 X.509 SVID，全程无需重启业务进程。\n" * 30)
            + "\n## Section 4: NAT 网关端口耗尽缓解策略\n"
            + ("单个 NAT 出口 IP 针对同一目标仅提供约 55,000 个临时 SNAT 端口，大流量批处理集群应分散至多出口 IP 或改走 VPC Gateway Endpoint 直连对象存储。\n" * 50)
        ),
    },
    {
        "name": "frontend-perf-mega-reference",
        "domain": "Engineering Tooling",
        "must": False,
        "topic": "超长前端渲染优化、React hydration mismatch 排障与代码分包手册",
        "triggers": ["hydration mismatch", "LCP优化", "bundle splitting", "Core Web Vitals"],
        "desc": "超过 15,000 字符的前端性能参考手册，专门用于验收超预算长文的精确命中节摘录交付。",
        "type": "reference",
        "body": (
            "# 前端性能优化全景手册（Frontend Performance Mega Reference）\n\n"
            + "## Section 1: 首屏关键 CSS 内联与字体预加载\n"
            + ("将首屏关键样式控制在 14KB 压缩以内并内联，同时对 WOFF2 可变字体开启 `font-display: swap` 与 preload，彻底消除布局偏移 CLS。\n" * 55)
            + "\n## Section 2: React Hydration Mismatch 排障与修复\n"
            + "服务端渲染（SSR）产出 HTML 与客户端首次水合结果不一致时会报 `hydration mismatch`，常见诱因是在渲染期直接调用 `Date.now()`、`Math.random()` 或在 `useEffect` 外读取 `window.innerWidth`。"
            + "标准修法是由服务端 Props 透传确定性 UTC 时间戳，并将依赖视口尺寸的组件包裹在 `mounted` 客户端状态门控之后。\n"
            + ("建议在 CI 流水线中通过无头 Playwright 监听 console 警告，一旦出现 hydration mismatch 直接阻断 PR 合并。\n" * 35)
            + "\n## Section 3: 路由级代码分包与 Tree Shaking\n"
            + ("内部组件库显式标记 `sideEffects: false`，重型图表与编辑器路由全部采用动态 `import()` 懒加载，将首屏 JS 体积压在 180KB gzip 以内。\n" * 55)
        ),
    },
]

ARCHIVES: list[tuple[str, str]] = [
    ("distributed-incidents-archive", "历史分布式故障归档记录（>8K 字符）"),
    ("build-migration-log-archive", "历史构建与容器迁移日志归档（>8K 字符）"),
    ("product-reviews-归档", "历史供应商招采评审记录归档（>8K 字符）"),
    ("tooling-experiments-归档", "历史桌面工具实验记录归档（>8K 字符）"),
]


def build_vault() -> None:
    assert len(DOCS) == 48, f"Expected 48 primary docs, got {len(DOCS)}"
    if VAULT_DIR.exists():
        import shutil
        shutil.rmtree(VAULT_DIR)
    MEM_DIR.mkdir(parents=True, exist_ok=True)

    _write_lf(
        VAULT_DIR / "DIRECTIVES.md",
        """# Engineering Operating Directives

## Core Principles
- Always inspect evidence first before editing shared assets (Evidence -> Plan -> Approve -> Execute).
- Never bypass out-of-band human approval when proposing memory writes.
- Keep Markdown files UTF-8 + LF with valid YAML frontmatter.
""",
    )

    _write_lf(
        MEM_DIR / "memory-writing-rules.md",
        """---
name: memory-writing-rules
description: Authoritative schema and quality rules required before calling memory_propose.
type: reference
---

# Memory Writing Rules

1. Every memory file must start with valid YAML frontmatter containing `name`, `description`, and `type`.
2. Keep notes concise, factual, and in handbook style without conversational filler.
3. Update `INDEX.md` in strict 3-column format `| [[filename]] | Topic | Triggers |` without backticks around wikilinks.
""",
    )

    by_domain: dict[str, list[dict[str, object]]] = {}
    for d in DOCS:
        name = str(d["name"])
        desc = str(d["desc"])
        dtype = str(d["type"])
        body = str(d["body"]).strip()
        md = f"---\nname: {name}\ndescription: {desc}\ntype: {dtype}\n---\n\n{body}\n"
        _write_lf(MEM_DIR / f"{name}.md", md)
        by_domain.setdefault(str(d["domain"]), []).append(d)

    for arc_name, arc_desc in ARCHIVES:
        sections = []
        for idx in range(1, 10):
            sections.append(
                f"## Archive Chapter {idx}\n"
                + (f"归档历史记录 {arc_name} 第 {idx} 节，用于验证分层大纲与按节展开能力。\n" * 16)
            )
        arc_md = (
            f"---\nname: {arc_name}\ndescription: {arc_desc}\ntype: reference\n---\n\n"
            f"# {arc_name}\n\n" + "\n".join(sections)
        )
        _write_lf(MEM_DIR / f"{arc_name}.md", arc_md)

    idx_lines = ["# Personal Fact Source Index (Public Synthetic Benchmark Vault)", ""]
    domain_order = [
        "Behavioral Constraints",
        "Distributed Systems",
        "Build & Runtime Troubleshooting",
        "Data & Search Engineering",
        "Product Specs & Operations",
        "Engineering Tooling",
    ]
    for dom in domain_order:
        idx_lines.append(f"## {dom}")
        idx_lines.append("")
        idx_lines.append("| File | Topic | Triggers |")
        idx_lines.append("|---|---|---|")
        for d in by_domain[dom]:
            prefix = "⚠️ " if d["must"] else ""
            trigs = ",".join(str(t) for t in d["triggers"])  # type: ignore[union-attr]
            idx_lines.append(f"| {prefix}[[{d['name']}]] | {d['topic']} | {trigs} |")
        idx_lines.append("")

    _write_lf(MEM_DIR / "INDEX.md", "\n".join(idx_lines))


def build_benchmark_json() -> None:
    """Create strict Dev (20) / Held-Out Test (30) turn-level benchmark sessions."""
    dev_cases = [
        # trigger_noise (3)
        {
            "id": "pub_dev_01",
            "split": "dev",
            "bucket": "trigger_noise",
            "turns": ["起新服务前先查一下本地监听端口分配表，9120 是不是被占用了？"],
            "turn_essential": [{"doc": "local-port-governance", "first_needed_turn": 0, "latest_useful_turn": 0}],
            "turn_acceptable": [["opentelemetry-span-sampling", "proxy-loopback-bypass"]],
            "strict_zero_rel_turns": [False],
        },
        {
            "id": "pub_dev_02",
            "split": "dev",
            "bucket": "trigger_noise",
            "turns": ["这份供应商技术方案里有甲方提前提供 GPU 和数据集才能验收的条款，帮我按红线改掉"],
            "turn_essential": [
                {"doc": "contract-liability-redline", "first_needed_turn": 0, "latest_useful_turn": 0},
                {"doc": "proposal-neutral-tone", "first_needed_turn": 0, "latest_useful_turn": 0},
            ],
            "turn_acceptable": [["vendor-scorecard-rubric"]],
            "strict_zero_rel_turns": [False],
        },
        {
            "id": "pub_dev_03",
            "split": "dev",
            "bucket": "trigger_noise",
            "turns": ["开源发布前我们要把 token 和密钥脱敏规范再核对一遍"],
            "turn_essential": [{"doc": "secret-hygiene-policy", "first_needed_turn": 0, "latest_useful_turn": 0}],
            "turn_acceptable": [["ci-secret-scanner-setup"]],
            "strict_zero_rel_turns": [False],
        },
        # trigger_miss (4 — paraphrase / zero exact trigger)
        {
            "id": "pub_dev_04",
            "split": "dev",
            "bucket": "trigger_miss",
            "turns": ["电脑休眠醒来之后 Linux 子系统突然解析不了域名连不上网，怎么快速修？"],
            "turn_essential": [{"doc": "wsl-network-sleep-recovery", "first_needed_turn": 0, "latest_useful_turn": 0}],
            "turn_acceptable": [["proxy-loopback-bypass"]],
            "strict_zero_rel_turns": [False],
        },
        {
            "id": "pub_dev_05",
            "split": "dev",
            "bucket": "trigger_miss",
            "turns": ["用代码批量改 Word 文档时怎么防止把别人留的审阅批注全部清空？"],
            "turn_essential": [{"doc": "docx-comment-safe-editor", "first_needed_turn": 0, "latest_useful_turn": 0}],
            "turn_acceptable": [[]],
            "strict_zero_rel_turns": [False],
        },
        {
            "id": "pub_dev_06",
            "split": "dev",
            "bucket": "trigger_miss",
            "turns": ["任务栏那个实时显示上传下载速率和出口城市的小工具是怎么轮询网卡的？"],
            "turn_essential": [{"doc": "netmeter-floating-widget", "first_needed_turn": 0, "latest_useful_turn": 0}],
            "turn_acceptable": [["desktop-tray-icon-pipeline"]],
            "strict_zero_rel_turns": [False],
        },
        {
            "id": "pub_dev_07",
            "split": "dev",
            "bucket": "trigger_miss",
            "turns": ["白天业务高峰期能不能直接在主库上执行 DROP COLUMN 删旧字段？"],
            "turn_essential": [{"doc": "migration-freeze-rule", "first_needed_turn": 0, "latest_useful_turn": 0}],
            "turn_acceptable": [["ledger-shard-rebalance"]],
            "strict_zero_rel_turns": [False],
        },
        # multi_turn_graph (4)
        {
            "id": "pub_dev_08",
            "split": "dev",
            "bucket": "multi_turn_graph",
            "turns": [
                "帮我复习一下三通道混合检索的整体架构设计",
                "那零触发时的非对称门控分了哪几条分支？",
            ],
            "turn_essential": [
                {"doc": "hybrid-retrieval-fusion", "first_needed_turn": 0, "latest_useful_turn": 0},
                {"doc": "asymmetric-gating-policy", "first_needed_turn": 1, "latest_useful_turn": 1},
            ],
            "turn_acceptable": [["asymmetric-gating-policy", "wikilink-graph-expansion"], ["wikilink-graph-expansion"]],
            "strict_zero_rel_turns": [False, False],
        },
        {
            "id": "pub_dev_09",
            "split": "dev",
            "bucket": "multi_turn_graph",
            "turns": [
                "我们桌面小工具的托盘 SVG 转 ICO 流水线是怎么统一构建的？",
                "顺便看下快捷记事那个浮窗的快捷键冲突之前改成了什么键？",
            ],
            "turn_essential": [
                {"doc": "desktop-tray-icon-pipeline", "first_needed_turn": 0, "latest_useful_turn": 0},
                {"doc": "quicknote-hotkey-utility", "first_needed_turn": 1, "latest_useful_turn": 1},
            ],
            "turn_acceptable": [["quicknote-hotkey-utility", "netmeter-floating-widget"], ["netmeter-floating-widget"]],
            "strict_zero_rel_turns": [False, False],
        },
        {
            "id": "pub_dev_10",
            "split": "dev",
            "bucket": "multi_turn_graph",
            "turns": [
                "夜间 Apache Iceberg 小文件合并任务是怎么配置排序和块大小的？",
                "它下游关联的数仓新鲜度告警几点算违约？",
            ],
            "turn_essential": [
                {"doc": "parquet-compaction-job", "first_needed_turn": 0, "latest_useful_turn": 0},
                {"doc": "warehouse-sla-monitoring", "first_needed_turn": 1, "latest_useful_turn": 1},
            ],
            "turn_acceptable": [["warehouse-sla-monitoring"], []],
            "strict_zero_rel_turns": [False, False],
        },
        {
            "id": "pub_dev_11",
            "split": "dev",
            "bucket": "multi_turn_graph",
            "turns": [
                "帮我查一下账本分片扩容时的双写对账步骤",
                "消费端怎么靠幂等键防重复消息？",
            ],
            "turn_essential": [
                {"doc": "ledger-shard-rebalance", "first_needed_turn": 0, "latest_useful_turn": 0},
                {"doc": "outbox-idempotency-keys", "first_needed_turn": 1, "latest_useful_turn": 1},
            ],
            "turn_acceptable": [["migration-freeze-rule", "outbox-idempotency-keys"], ["kafka-consumer-lag-triage"]],
            "strict_zero_rel_turns": [False, False],
        },
        # short_topic_switch (3)
        {
            "id": "pub_dev_12",
            "split": "dev",
            "bucket": "short_topic_switch",
            "turns": [
                "帮我看下桌面托盘图标 SVG 转 ICO 的规范",
                "换个题：查下 cmake 编译报错",
            ],
            "turn_essential": [
                {"doc": "desktop-tray-icon-pipeline", "first_needed_turn": 0, "latest_useful_turn": 0},
                {"doc": "cmake-autorun-cmd-break", "first_needed_turn": 1, "latest_useful_turn": 1},
            ],
            "turn_acceptable": [[], []],
            "strict_zero_rel_turns": [False, False],
        },
        {
            "id": "pub_dev_13",
            "split": "dev",
            "bucket": "short_topic_switch",
            "turns": [
                "介绍一下 Parquet 小文件合并任务",
                "写个二分查找",
                "再写个快速排序",
                "今天天气真不错",
            ],
            "turn_essential": [
                {"doc": "parquet-compaction-job", "first_needed_turn": 0, "latest_useful_turn": 0},
            ],
            "turn_acceptable": [[], [], [], []],
            "strict_zero_rel_turns": [False, True, True, True],
        },
        {
            "id": "pub_dev_14",
            "split": "dev",
            "bucket": "short_topic_switch",
            "turns": [
                "查一下 Redis 热Key 的本地缓存方案",
                "查一下 Debezium WAL 膨胀",
            ],
            "turn_essential": [
                {"doc": "redis-hotkey-local-cache", "first_needed_turn": 0, "latest_useful_turn": 0},
                {"doc": "cdc-debezium-snapshot", "first_needed_turn": 1, "latest_useful_turn": 1},
            ],
            "turn_acceptable": [[], []],
            "strict_zero_rel_turns": [False, False],
        },
        # tech_identifier_tail (3)
        {
            "id": "pub_dev_15",
            "split": "dev",
            "bucket": "tech_identifier_tail",
            "turns": ["排查 shard leader 租约超时问题，客户端调用 getShardLeader 时偶发脑裂怎么防？"],
            "turn_essential": [{"doc": "shard-leader-election", "first_needed_turn": 0, "latest_useful_turn": 0}],
            "turn_acceptable": [["retry-budget-circuit-breaker"]],
            "strict_zero_rel_turns": [False],
        },
        {
            "id": "pub_dev_16",
            "split": "dev",
            "bucket": "tech_identifier_tail",
            "turns": ["我们 C++ 网关在突发流量后 RSS 下不来，jemalloc 的 decay 参数怎么调？"],
            "turn_essential": [{"doc": "cpp-allocator-arena-tuning", "first_needed_turn": 0, "latest_useful_turn": 0}],
            "turn_acceptable": [["http2-goaway-drain"]],
            "strict_zero_rel_turns": [False],
        },
        {
            "id": "pub_dev_17",
            "split": "dev",
            "bucket": "tech_identifier_tail",
            "turns": [
                "Our batch service logged routine info messages before crashing:\n"
                + ("INFO worker_pool heartbeat ok elapsed_ms=12 active_threads=8 queue_depth=0\n" * 6)
                + "FATAL upstream call aborted: RetryBudgetExceeded after grpc_deadline_ms=1500"
            ],
            "turn_essential": [{"doc": "retry-budget-circuit-breaker", "first_needed_turn": 0, "latest_useful_turn": 0}],
            "turn_acceptable": [["shard-leader-election"]],
            "strict_zero_rel_turns": [False],
        },
        # strict_zero_relevance (3)
        {
            "id": "pub_dev_18",
            "split": "dev",
            "bucket": "strict_zero_relevance",
            "turns": ["帮我用 Python 写一个合并两个有序链表的函数，附带 3 个边界测试用例"],
            "turn_essential": [],
            "turn_acceptable": [[]],
            "strict_zero_rel_turns": [True],
        },
        {
            "id": "pub_dev_19",
            "split": "dev",
            "bucket": "strict_zero_relevance",
            "turns": ["把下面这段英文产品简介翻译成自然流畅的中文，不要逐字直译"],
            "turn_essential": [],
            "turn_acceptable": [[]],
            "strict_zero_rel_turns": [True],
        },
        {
            "id": "pub_dev_20",
            "split": "dev",
            "bucket": "strict_zero_relevance",
            "turns": ["计算一个半径 5 厘米、高 12 厘米圆柱体的表面积和体积"],
            "turn_essential": [],
            "turn_acceptable": [[]],
            "strict_zero_rel_turns": [True],
        },
    ]

    # 30 HELD-OUT TEST SESSIONS (5 per bucket; frozen — NEVER tuned on!)
    test_cases = [
        # 1. trigger_noise (5)
        {
            "id": "pub_test_01",
            "split": "test",
            "bucket": "trigger_noise",
            "turns": ["帮我按团队模板整理本周工程周报和个人思考，不要写流水账"],
            "turn_essential": [{"doc": "weekly-status-template", "first_needed_turn": 0, "latest_useful_turn": 0}],
            "turn_acceptable": [[]],
            "strict_zero_rel_turns": [False],
        },
        {
            "id": "pub_test_02",
            "split": "test",
            "bucket": "trigger_noise",
            "turns": ["新起一个本地测试服务，帮我确认一下 9240 和 8795 这两个端口的归属"],
            "turn_essential": [{"doc": "local-port-governance", "first_needed_turn": 0, "latest_useful_turn": 0}],
            "turn_acceptable": [["proxy-loopback-bypass"]],
            "strict_zero_rel_turns": [False],
        },
        {
            "id": "pub_test_03",
            "split": "test",
            "bucket": "trigger_noise",
            "turns": ["对外发一份招采方案评估反馈，怎么保持中性措辞并且守住甲方免责红线？"],
            "turn_essential": [
                {"doc": "contract-liability-redline", "first_needed_turn": 0, "latest_useful_turn": 0},
                {"doc": "proposal-neutral-tone", "first_needed_turn": 0, "latest_useful_turn": 0},
            ],
            "turn_acceptable": [["vendor-scorecard-rubric"]],
            "strict_zero_rel_turns": [False],
        },
        {
            "id": "pub_test_04",
            "split": "test",
            "bucket": "trigger_noise",
            "turns": ["发版灰度 5% 到 25% 期间触发自动回滚的错误率和延迟阈值是多少？"],
            "turn_essential": [{"doc": "release-canary-checklist", "first_needed_turn": 0, "latest_useful_turn": 0}],
            "turn_acceptable": [["http2-goaway-drain"]],
            "strict_zero_rel_turns": [False],
        },
        {
            "id": "pub_test_05",
            "split": "test",
            "bucket": "trigger_noise",
            "turns": ["我们要下线一个旧版 REST 字段，Sunset 响应头至少要提前多少天挂出来？"],
            "turn_essential": [{"doc": "api-versioning-deprecation", "first_needed_turn": 0, "latest_useful_turn": 0}],
            "turn_acceptable": [[]],
            "strict_zero_rel_turns": [False],
        },
        # 2. trigger_miss (5 — paraphrase / zero exact trigger)
        {
            "id": "pub_test_06",
            "split": "test",
            "bucket": "trigger_miss",
            "turns": ["本地开了全局代理之后，Python 请求本机 127.0.0.1 的接口总是报错连不上，怎么绕开？"],
            "turn_essential": [{"doc": "proxy-loopback-bypass", "first_needed_turn": 0, "latest_useful_turn": 0}],
            "turn_acceptable": [["local-port-governance", "wsl-network-sleep-recovery"]],
            "strict_zero_rel_turns": [False],
        },
        {
            "id": "pub_test_07",
            "split": "test",
            "bucket": "trigger_miss",
            "turns": ["把一篇很长的技术书稿拆成每段两百字左右、适合语音合成朗读的口播稿有什么规则？"],
            "turn_essential": [{"doc": "audio-script-segmenter", "first_needed_turn": 0, "latest_useful_turn": 0}],
            "turn_acceptable": [["tts-voice-quota-guide"]],
            "strict_zero_rel_turns": [False],
        },
        {
            "id": "pub_test_08",
            "split": "test",
            "bucket": "trigger_miss",
            "turns": ["高并发下单个缓存键把一个分片 CPU 打满，怎么在应用进程里加一层短时防击穿屏蔽？"],
            "turn_essential": [{"doc": "redis-hotkey-local-cache", "first_needed_turn": 0, "latest_useful_turn": 0}],
            "turn_acceptable": [[]],
            "strict_zero_rel_turns": [False],
        },
        {
            "id": "pub_test_09",
            "split": "test",
            "bucket": "trigger_miss",
            "turns": ["为什么把所有正常请求都全量采样存链路太贵，我们之前定的慢请求和报错保留比例是多少？"],
            "turn_essential": [{"doc": "opentelemetry-span-sampling", "first_needed_turn": 0, "latest_useful_turn": 0}],
            "turn_acceptable": [["local-port-governance"]],
            "strict_zero_rel_turns": [False],
        },
        {
            "id": "pub_test_10",
            "split": "test",
            "bucket": "trigger_miss",
            "turns": ["如果在沙箱化的 IDE 后台代理里拉起桌面审批弹窗，为什么用户屏幕上看不到窗口？"],
            "turn_essential": [{"doc": "windows-desktop-session-trap", "first_needed_turn": 0, "latest_useful_turn": 0}],
            "turn_acceptable": [[]],
            "strict_zero_rel_turns": [False],
        },
        # 3. multi_turn_graph (5 — multi-turn + 1-hop wikilink follow-ups)
        {
            "id": "pub_test_11",
            "split": "test",
            "bucket": "multi_turn_graph",
            "turns": [
                "帮我查一下 SEV-1 事故后的无指责复盘报告必须包含哪几段？",
                "那故障刚发生时，几分钟内必须响应和拉通升级？",
            ],
            "turn_essential": [
                {"doc": "incident-postmortem-guide", "first_needed_turn": 0, "latest_useful_turn": 0},
                {"doc": "oncall-escalation-matrix", "first_needed_turn": 1, "latest_useful_turn": 1},
            ],
            "turn_acceptable": [["oncall-escalation-matrix"], []],
            "strict_zero_rel_turns": [False, False],
        },
        {
            "id": "pub_test_12",
            "split": "test",
            "bucket": "multi_turn_graph",
            "turns": [
                "我们要给 4 家供应商的投标书做量化打分，权重怎么分配的？",
                "如果有家方案里把交付前提甩给了甲方，对应的红线是什么？",
            ],
            "turn_essential": [
                {"doc": "vendor-scorecard-rubric", "first_needed_turn": 0, "latest_useful_turn": 0},
                {"doc": "contract-liability-redline", "first_needed_turn": 1, "latest_useful_turn": 1},
            ],
            "turn_acceptable": [["contract-liability-redline", "proposal-neutral-tone"], ["proposal-neutral-tone"]],
            "strict_zero_rel_turns": [False, False],
        },
        {
            "id": "pub_test_13",
            "split": "test",
            "bucket": "multi_turn_graph",
            "turns": [
                "讲一下我们用事务发件箱配合幂等键防消息重复的设计",
                "那如果下游消费太慢导致 Kafka 消费组不停触发 rebalance 风暴怎么调参？",
            ],
            "turn_essential": [
                {"doc": "outbox-idempotency-keys", "first_needed_turn": 0, "latest_useful_turn": 0},
                {"doc": "kafka-consumer-lag-triage", "first_needed_turn": 1, "latest_useful_turn": 1},
            ],
            "turn_acceptable": [["kafka-consumer-lag-triage", "ledger-shard-rebalance"], []],
            "strict_zero_rel_turns": [False, False],
        },
        {
            "id": "pub_test_14",
            "split": "test",
            "bucket": "multi_turn_graph",
            "turns": [
                "白板讲解视频的文稿按什么字数切分成口播段？",
                "合成配音时选用哪个音色，怎么用 ffmpeg 去呼吸伪影？",
            ],
            "turn_essential": [
                {"doc": "audio-script-segmenter", "first_needed_turn": 0, "latest_useful_turn": 0},
                {"doc": "tts-voice-quota-guide", "first_needed_turn": 1, "latest_useful_turn": 1},
            ],
            "turn_acceptable": [["tts-voice-quota-guide"], []],
            "strict_zero_rel_turns": [False, False],
        },
        {
            "id": "pub_test_15",
            "split": "test",
            "bucket": "multi_turn_graph",
            "turns": [
                "回顾一下 1-hop wikilink 图谱扩展和种子衰减机制",
                "我们论文里的逐轮及时召回和 Bootstrap 置信区间是怎么定义的？",
            ],
            "turn_essential": [
                {"doc": "wikilink-graph-expansion", "first_needed_turn": 0, "latest_useful_turn": 0},
                {"doc": "turn-level-eval-methodology", "first_needed_turn": 1, "latest_useful_turn": 1},
            ],
            "turn_acceptable": [["hybrid-retrieval-fusion", "turn-level-eval-methodology"], ["hybrid-retrieval-fusion"]],
            "strict_zero_rel_turns": [False, False],
        },
        # 4. short_topic_switch (5 — paired contrast for P2-4!)
        {
            "id": "pub_test_16",
            "split": "test",
            "bucket": "short_topic_switch",
            "turns": [
                "帮我查下 Envoy 处理 HTTP/2 GOAWAY 优雅下线的步骤",
                "换个题：gitleaks 怎么配？",
            ],
            "turn_essential": [
                {"doc": "http2-goaway-drain", "first_needed_turn": 0, "latest_useful_turn": 0},
                {"doc": "ci-secret-scanner-setup", "first_needed_turn": 1, "latest_useful_turn": 1},
            ],
            "turn_acceptable": [[], ["secret-hygiene-policy"]],
            "strict_zero_rel_turns": [False, False],
        },
        {
            "id": "pub_test_17",
            "split": "test",
            "bucket": "short_topic_switch",
            "turns": [
                "查一下 ONNX CPU 线程数怎么固定",
                "帮我写个反转字符串的函数",
                "再写个判断回文的函数",
                "那 99.95% 可用性赔付几折？",
            ],
            "turn_essential": [
                {"doc": "onnx-cpu-thread-pinning", "first_needed_turn": 0, "latest_useful_turn": 0},
                {"doc": "customer-sla-credit-tiers", "first_needed_turn": 3, "latest_useful_turn": 3},
            ],
            "turn_acceptable": [[], [], [], []],
            "strict_zero_rel_turns": [False, True, True, False],
        },
        {
            "id": "pub_test_18",
            "split": "test",
            "bucket": "short_topic_switch",
            "turns": [
                "查一下我们的向量缓存 v2 manifest 格式",
                "改查：Node.js ERR_REQUIRE_ESM",
            ],
            "turn_essential": [
                {"doc": "vector-cache-v2-format", "first_needed_turn": 0, "latest_useful_turn": 0},
                {"doc": "nodejs-esm-cjs-interop", "first_needed_turn": 1, "latest_useful_turn": 1},
            ],
            "turn_acceptable": [[], []],
            "strict_zero_rel_turns": [False, False],
        },
        {
            "id": "pub_test_19",
            "split": "test",
            "bucket": "short_topic_switch",
            "turns": [
                "看看轻量级 2 页 RFC 架构评审文档要写哪些章节",
                "顺便问下，1+2+...+100 等于多少？",
            ],
            "turn_essential": [
                {"doc": "design-doc-rfc-process", "first_needed_turn": 0, "latest_useful_turn": 0},
            ],
            "turn_acceptable": [[], []],
            "strict_zero_rel_turns": [False, True],
        },
        {
            "id": "pub_test_20",
            "split": "test",
            "bucket": "short_topic_switch",
            "turns": [
                "查下 docker镜像 用 BuildKit 缓存挂载怎么提速",
                "换个题：uv 虚拟环境命令",
            ],
            "turn_essential": [
                {"doc": "docker-buildx-cache-mount", "first_needed_turn": 0, "latest_useful_turn": 0},
                {"doc": "python-uv-venv-isolation", "first_needed_turn": 1, "latest_useful_turn": 1},
            ],
            "turn_acceptable": [[], []],
            "strict_zero_rel_turns": [False, False],
        },
        # 5. tech_identifier_tail (5 — P2-2 + P2-5 long doc)
        {
            "id": "pub_test_21",
            "split": "test",
            "bucket": "tech_identifier_tail",
            "turns": [
                "CI runner output (unrelated build preamble):\n"
                + ("Step [cache]: checked layer digest sha256:0000111122223333 status=hit duration=40ms\n" * 6)
                + "ERROR: CMake configure failed: compiler is broken — The system cannot find the path specified"
            ],
            "turn_essential": [{"doc": "cmake-autorun-cmd-break", "first_needed_turn": 0, "latest_useful_turn": 0}],
            "turn_acceptable": [[]],
            "strict_zero_rel_turns": [False],
        },
        {
            "id": "pub_test_22",
            "split": "test",
            "bucket": "tech_identifier_tail",
            "turns": ["排查 wsl网络 睡眠唤醒后断网怎么快速恢复？"],
            "turn_essential": [{"doc": "wsl-network-sleep-recovery", "first_needed_turn": 0, "latest_useful_turn": 0}],
            "turn_acceptable": [["proxy-loopback-bypass"]],
            "strict_zero_rel_turns": [False],
        },
        {
            "id": "pub_test_23",
            "split": "test",
            "bucket": "tech_identifier_tail",
            "turns": ["Check how triggerElectionRound and getShardLeader avoid split-brain when clock skew happens"],
            "turn_essential": [{"doc": "shard-leader-election", "first_needed_turn": 0, "latest_useful_turn": 0}],
            "turn_acceptable": [["retry-budget-circuit-breaker"]],
            "strict_zero_rel_turns": [False],
        },
        {
            "id": "pub_test_24",
            "split": "test",
            "bucket": "tech_identifier_tail",
            "turns": ["查一下我们云网络手册里 mTLS证书轮换 SPIFFE 双根信任包怎么零中断切换？"],
            "turn_essential": [{"doc": "cloud-networking-mega-handbook", "first_needed_turn": 0, "latest_useful_turn": 0}],
            "turn_acceptable": [[]],
            "strict_zero_rel_turns": [False],
        },
        {
            "id": "pub_test_25",
            "split": "test",
            "bucket": "tech_identifier_tail",
            "turns": ["React 服务端渲染报 hydration mismatch 错误时怎么排查和修复？"],
            "turn_essential": [{"doc": "frontend-perf-mega-reference", "first_needed_turn": 0, "latest_useful_turn": 0}],
            "turn_acceptable": [[]],
            "strict_zero_rel_turns": [False],
        },
        # 6. strict_zero_relevance (5 sessions, 7 strict zero-rel turns + 3 in short_topic_switch = 10 total!)
        {
            "id": "pub_test_26",
            "split": "test",
            "bucket": "strict_zero_relevance",
            "turns": ["用 Python 写一个求最大公约数和最小公倍数的工具函数"],
            "turn_essential": [],
            "turn_acceptable": [[]],
            "strict_zero_rel_turns": [True],
        },
        {
            "id": "pub_test_27",
            "split": "test",
            "bucket": "strict_zero_relevance",
            "turns": ["解释一下 SQL 中 INNER JOIN 和 LEFT JOIN 的区别，给个 3 行示例表"],
            "turn_essential": [],
            "turn_acceptable": [[]],
            "strict_zero_rel_turns": [True],
        },
        {
            "id": "pub_test_28",
            "split": "test",
            "bucket": "strict_zero_relevance",
            "turns": [
                "帮我把这段 30 字的生日祝福润色得更自然一点",
                "再给一个偏幽默简短的版本",
            ],
            "turn_essential": [],
            "turn_acceptable": [[], []],
            "strict_zero_rel_turns": [True, True],
        },
        {
            "id": "pub_test_29",
            "split": "test",
            "bucket": "strict_zero_relevance",
            "turns": [
                "写一个正则表达式匹配 YYYY-MM-DD 格式的日期",
                "补 2 个非法日期的测试用例",
            ],
            "turn_essential": [],
            "turn_acceptable": [[], []],
            "strict_zero_rel_turns": [True, True],
        },
        {
            "id": "pub_test_30",
            "split": "test",
            "bucket": "strict_zero_relevance",
            "turns": ["快速排序的平均时间复杂度和最坏时间复杂度分别是什么？"],
            "turn_essential": [],
            "turn_acceptable": [[]],
            "strict_zero_rel_turns": [True],
        },
    ]

    assert len(dev_cases) == 20
    assert len(test_cases) == 30

    payload = {
        "schema_version": 2,
        "description": "Zero-PII redistributable bilingual turn-level benchmark (48 primary docs + 4 archives; 20 dev + 30 frozen held-out test sessions).",
        "vault_rel_path": "public_vault",
        "cases": dev_cases + test_cases,
    }
    _write_lf(BENCH_DIR / "public_benchmark.json", json.dumps(payload, ensure_ascii=False, indent=2))


def main() -> None:
    build_vault()
    build_benchmark_json()
    print(f"Materialized 48 bilingual primary docs + 4 archives at {VAULT_DIR} and 50 turn-level sessions at {BENCH_DIR / 'public_benchmark.json'}")


if __name__ == "__main__":
    main()

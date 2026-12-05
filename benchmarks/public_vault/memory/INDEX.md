# Personal Fact Source Index (Public Synthetic Benchmark Vault)

## Behavioral Constraints

| File | Topic | Triggers |
|---|---|---|
| ⚠️ [[contract-liability-redline]] | 招采合同与标书甲方义务红线（严禁给乙方留免责口子） | 合同,标书,免责条款,RFP,liability |
| ⚠️ [[proposal-neutral-tone]] | 对外技术方案与招采反馈的中性客观口径规范 | 方案,技术方案,对外反馈,标书语气,tone |
| ⚠️ [[local-port-governance]] | 本机 localhost 开发服务监听端口分配台账 | 端口,port,8795,9120,监听端口 |
| ⚠️ [[evidence-before-edit]] | 先取证后方案、拍板再执行的共用资产修改纪律 | 重构,修改规范,审批流程,workflow |
| ⚠️ [[secret-hygiene-policy]] | 代码仓库与公开基准的零密钥脱敏铁律 | 密钥,token,secret,脱敏,开源发布 |
| ⚠️ [[migration-freeze-rule]] | 数据库表结构迁移停机窗口与双写删列禁令 | 数据库迁移,DDL,schema,停机窗口 |

## Distributed Systems

| File | Topic | Triggers |
|---|---|---|
| [[shard-leader-election]] | Raft 分片选主协议、getShardLeader 租约超时与脑裂防护 | getShardLeader,Raft,选主,lease timeout |
| [[retry-budget-circuit-breaker]] | 自适应重试预算 RetryBudgetExceeded 与 grpc_deadline_ms 透传 | RetryBudgetExceeded,grpc_deadline_ms,熔断,重试风暴 |
| [[http2-goaway-drain]] | Envoy 代理 HTTP/2 GOAWAY 长连接优雅下线流程 | HTTP/2,GOAWAY,Envoy,优雅下线 |
| [[cpp-allocator-arena-tuning]] | C++ 高并发网关 jemalloc 内存衰减与 Protobuf Arena 调优 | C++,jemalloc,Protobuf Arena,内存碎片 |
| [[ledger-shard-rebalance]] | 账本库零停机分片扩容与双写对账校验手册 | 分片扩容,账本,rebalance,双写对账 |
| [[outbox-idempotency-keys]] | 事务发件箱（Outbox）模式与消费端幂等键去重设计 | outbox,幂等键,idempotency_key,消息重复 |
| [[kafka-consumer-lag-triage]] | Kafka 消费积压、rebalance 风暴与 max_poll_interval_ms 调参 | Kafka,消费积压,max_poll_interval_ms,rebalance storm |
| [[redis-hotkey-local-cache]] | 高并发 Redis 热Key 单分片防击穿与进程内本地缓存屏蔽 | 热Key,Redis,本地缓存,singleflight |
| [[opentelemetry-span-sampling]] | OpenTelemetry 尾部链路采样策略（报错与慢请求全量保留） | OpenTelemetry,链路追踪,tail sampling,trace |

## Build & Runtime Troubleshooting

| File | Topic | Triggers |
|---|---|---|
| [[wsl-network-sleep-recovery]] | 电脑休眠唤醒或 VPN 切换后 WSL2 断网与 DNS 恢复手册 | WSL网络,断网恢复,resolv.conf,睡眠唤醒 |
| [[proxy-loopback-bypass]] | 全局 HTTP 代理劫持本机 127.0.0.1 回环接口的绕开方案 | ECONNREFUSED,NO_PROXY,本地代理,502 Bad Gateway |
| [[docker-buildx-cache-mount]] | Docker BuildKit 缓存挂载与多阶段镜像构建加速实践 | Docker镜像,BuildKit,缓存挂载,镜像构建慢 |
| [[ci-secret-scanner-setup]] | 本地 pre-commit 与 CI gitleaks 密钥熵值扫描配置 | gitleaks,pre-commit,密钥扫描,CI安全检查 |
| [[cmake-autorun-cmd-break]] | Windows 注册表 AutoRun 导致 CMake/Ninja 编译报 compiler is broken | compiler is broken,AutoRun,cmake,The system cannot find the path specified |
| [[nodejs-esm-cjs-interop]] | Node.js ERR_REQUIRE_ESM 与 ESM/CommonJS 双入口兼容方案 | Node.js,ERR_REQUIRE_ESM,ESM,exports |
| [[python-uv-venv-isolation]] | Python uv 虚拟环境隔离与依赖主版本锁定规范 | uv,venv,wheelhouse,依赖锁定 |
| [[onnx-cpu-thread-pinning]] | ONNX Runtime CPU 线程数固定防止 WSL 推理抖动 | ONNX,fastembed,线程抖动,CPU推理慢 |
| [[windows-desktop-session-trap]] | 沙箱化 IDE 代理在隐藏 Win32 桌面（WinSta0\exebox）导致弹窗不可见陷阱 | WinSta0,exebox,弹窗看不见,GetThreadDesktop |

## Data & Search Engineering

| File | Topic | Triggers |
|---|---|---|
| [[hybrid-retrieval-fusion]] | 三通道混合检索融合架构（Trigger + BM25 + 本地 ONNX 向量 + RRF） | 混合检索,RRF,BM25,召回融合 |
| [[asymmetric-gating-policy]] | 非对称门控策略：强触发直通与零触发三条救回分支 | 非对称门控,双通道共证,pure_dense_rescue,误召回 |
| [[wikilink-graph-expansion]] | 1-hop [[wikilink]] 知识图谱扩展、种子 TTL 衰减与短换题隔离 | 知识图谱,wikilink,1-hop,种子衰减 |
| [[turn-level-eval-methodology]] | 论文级逐轮及时召回、严格静默率与配对 Bootstrap 置信区间方法 | 逐轮评测,Bootstrap,消融实验,timely recall |
| [[parquet-compaction-job]] | 夜间 Apache Iceberg / Parquet 小文件合并与排序块作业 | Parquet,Iceberg,小文件合并,compaction |
| [[warehouse-sla-monitoring]] | 数仓表产出新鲜度 SLA 告警与血缘归属监控 | 数仓SLA,数据延迟告警,freshness,血缘 |
| [[vector-cache-v2-format]] | 代际版本化原子 NPZ 与 manifest 向量缓存契约（v2） | 向量缓存,manifest.json,chunks_sha256,热加载 |
| [[cdc-debezium-snapshot]] | Debezium PostgreSQL 增量快照与 WAL 磁盘膨胀防护 | Debezium,CDC,WAL膨胀,incremental snapshot |

## Product Specs & Operations

| File | Topic | Triggers |
|---|---|---|
| [[vendor-scorecard-rubric]] | 供应商投标方案量化打分权重表与评估维度 | 评分标准,供应商评估,scorecard,招采评审 |
| [[weekly-status-template]] | 工程周报三段式模板与个人思考写作要求 | 周报,个人思考,进展汇报,weekly report |
| [[incident-postmortem-guide]] | SEV-1/SEV-2 故障无指责复盘报告模板与 5-Whys 清单 | 故障复盘,postmortem,SEV-1,根因分析 |
| [[oncall-escalation-matrix]] | 值班故障响应 SLA、5 分钟认领与拉通升级机制 | 值班响应,escalation,PagerDuty,告警升级 |
| [[release-canary-checklist]] | 渐进式 5% -> 25% -> 100% 灰度发布与自动回滚门禁 | 灰度发布,canary,回滚条件,发布检查 |
| [[api-versioning-deprecation]] | REST/MCP 接口向后兼容策略与 90 天 Sunset 弃用响应头 | 接口兼容,Sunset,API弃用,版本演进 |
| [[design-doc-rfc-process]] | 轻量级 2 页工程 RFC 技术设计文档评审与必写章节 | RFC,架构评审,技术设计文档,ADR |
| [[customer-sla-credit-tiers]] | 企业版 99.95% 可用性 SLA 承诺与服务费赔付梯度 | 可用性SLA,99.95%,赔付梯度,service credit |

## Engineering Tooling

| File | Topic | Triggers |
|---|---|---|
| [[desktop-tray-icon-pipeline]] | 桌面浮窗小工具托盘图标 SVG 转多尺寸 ICO 统一构建流水线 | 托盘图标,ICO生成,SVG,desktop utility |
| [[quicknote-hotkey-utility]] | 贴边快捷记事浮窗与 Win32 全局热键冲突修复记录 | 快捷记事浮窗,热键冲突,RegisterHotKey,quicknote |
| [[netmeter-floating-widget]] | 任务栏实时网速与出口城市监测贴边小浮窗设计 | 网速浮窗,出口城市,netmeter,带宽监控 |
| [[docx-comment-safe-editor]] | 用 python-docx 批量修改 Word 文档同时完整保留审阅批注的空 run 避坑 | docx批注,空run,python-docx,Word注释保留 |
| [[audio-script-segmenter]] | 长技术书稿按句末边界切分为 180–260 字自然口播朗读段规则 | 朗读切分,有声书脚本,TTS分段,narration |
| [[tts-voice-quota-guide]] | 云端 TTS 音色选择、配音额度与 ffmpeg 去呼吸伪影命令 | 配音额度,音色选择,TTS,去伪影 |
| [[cloud-networking-mega-handbook]] | 超长多区域 VPC 子网、BGP 对等与 SPIFFE mTLS 证书轮换全景手册 | BGP对等,mTLS证书轮换,VPC子网,mega handbook |
| [[frontend-perf-mega-reference]] | 超长前端渲染优化、React hydration mismatch 排障与代码分包手册 | hydration mismatch,LCP优化,bundle splitting,Core Web Vitals |

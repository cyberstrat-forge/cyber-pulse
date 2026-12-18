# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.10.11] - 2026-12-18

### Fixed

- 源质量验证与采集请求头不一致导致误判 + 拒绝原因缺失（#146）
  - `_fetch_web_samples` 抓 listing/文章样本改用 `connector._build_headers()`（含 config `user_agent`），RSS `_fetch_samples` 改用 `get_browser_headers()`：验证与采集同一套请求头。此前验证器用裸 httpx 默认 UA，部分站点 403 → 判 empty → 误置 pending_review 而采集一直正常（生产案例：Torq Blog，torq.io 默认 UA 403 / Mozilla UA 200）
  - 样本不足（< `MIN_SAMPLE_ITEMS`）或完整度不足时 `content_type` 仍可能是 article，`rejection_reason` 为 None → `pending_review=True` 而 `review_reason` 为空的不可解释状态；两分支补兜底，`is_valid=False` 必给出原因（生产案例：le1xia0）
  - `MIN_SAMPLE_ITEMS=3` 保持不变（web 分支 ≥1 是设计文档明确的例外，RSS 低频源保留人工审核门槛）

## [1.10.10] - 2026-12-17

### Fixed

- 源管理 API 契约修复——schema/脚本声明的字段不再被静默忽略（#143）
  - `update_source` 应用 `connector_type`（CONNECTOR_REGISTRY 校验，422 对齐 tier/status 风格）、`schedule_interval`、`pending_review`、`review_reason`
  - `needs_full_fetch` 补入 SourceCreate/SourceUpdate schema 并由 handler 应用（api.sh `--needs-full-fetch` 曾双重丢弃）
  - URL 变更检测按类型取键：`rss→feed_url`、`web/api→base_url`、`youtube→channel_url`（曾只认 feed_url，web/youtube 改地址不触发重采）
  - 解冻（FROZEN→ACTIVE）重置 `consecutive_failures`/`last_error_at`/`last_error_message`，残留计数不再污染 diagnose
  - 采集失败写入 `last_error_message`（截断 255）、成功清除（该列曾零写入点，diagnose 永远 null）
  - api 类型源补 test/validate 分发（曾误入 RSS 分支按 feed_url 处理）
  - api.sh `update --url` 对 web/api 写 `base_url`（曾误写 feed_url 并误触发重采），`create --url` 同步覆盖 api 类型
- upgrade 版本检测改用 `check-update.sh --json`，修复不带 `--version` 时静默退出（#142）
  - 非 JSON 模式输出美化横幅，`LATEST_VERSION=` 不上屏 → `grep` 落空 → `set -e` 静默退出

## [1.10.9] - 2026-12-17

### Fixed

- RSS 采集 WAF/anti-bot 救援 + 现代化浏览器 UA（#140）
  - `DEFAULT_USER_AGENT` Chrome/120 → Chrome/155：WAF 封锁过旧浏览器 UA（实测 genai.owasp.org Chrome/120→403、Chrome/131+→200），测试锚定 Chrome 主版本 ≥ 131 防止回退
  - `rss_discovery` 硬编码同款旧 UA 改为共享 `http_headers` 常量（单一事实来源）
  - `JinaAIClient.fetch_raw()`：`X-Return-Format: text` 返回原始文档；错误模式仅检查 Jina 警告前缀，避免安全资讯正文引用 "403 Forbidden"/"Access Denied" 被误判（#136 同源问题）
  - `RSSConnector` 直连 403/429 → Jina 救援获取原始 RSS XML → feedparser 正常解析；救援失败抛 `ConnectorError`（冻结链路不变）；与全文采集共享 20 RPM Redis 分布式限流

## [1.10.8] - 2026-12-16

### Fixed

- 质量检查 invalid pattern 仅匹配正文头部，避免正文引用误杀（#136）
  - `INVALID_CONTENT_PATTERNS` 由全正文子串匹配改为仅匹配正文前 500 字符（`INVALID_PATTERN_HEAD_CHARS`）
  - 错误页/JS challenge 横幅总在页面顶部，短错误页仍由长度规则（≥500 chars / ≥50 words）把关
  - 安全研究文章正文引用 "access denied"、"404 Not Found" 等短语不再被判为错误页 REJECTED

## [1.10.7] - 2026-08-11

### Fixed

- web 源阶段二候选判定遵守 `article_url_pattern` 优先（#129）
  - 阶段二预筛收敛为 `_is_article_page`（pattern 优先 -> base_url 恒 listing -> URL 形态三规则）
  - 数字 ID / 日期形态文章站点（`/news/123`）配 pattern 后不再被"末段纯数字"规则误杀
- web 源分页页 404 静默停止，不再整体失败（#130）
  - `_fetch_listing_pages` 分页页（page>1）`ConnectorError` 仅告警并停止翻页；base_url 失败仍整体报错

## [1.10.6] - 2026-08-11

### Added

- Web 类型情报源采集功能完整支持（R01-R37）
  - `fetch()` 重构为两阶段：listing 提取链接 -> 正文抓取；兼容直接配置文章 URL 的源
  - 新增 `set_existing_ids()` 增量过滤：`ingest_source` 预查 `Item.url`，已收录文章跳过正文抓取
  - URL 规范化：非 ASCII 字符 quote 编码（external_id 稳定），保留已有 `%XX` 转义
  - `_is_article_page` 重写：`article_url_pattern` 优先、base_url 恒按 listing、URL 形态三规则 + 正文质量门（`min_content_length`，默认 150）
  - 日期轻量校验：明显未来日期（> now+7d）回退收录时间
  - 新增 `BrowserFetcher`（Playwright 渲染兜底，`render_js: true` 按源启用）
  - 新增 `SourceQualityValidator.validate_web_source()`：抓文章样本评估质量（样本下限放宽至 ≥1 篇），创建/验证时执行
  - API 层 `test`/`validate`/`create` 增加 web 分支；`ValidationResponse` 新增 `warnings` 字段；无 `link_pattern` 时提示配置
  - `api.sh sources create` 支持 web 类型与 `--config` JSON 透传
  - `docs/source-config-examples.md` Web 部分重写为实际配置键

## [1.10.5] - 2026-07-30

### Fixed

- 调度器按 `next_ingest_at` 过滤到期源，`schedule_interval` 真正生效
  - `run_scheduled_collection` 只采集 `next_ingest_at` 已到期的源（或未设置的新源）
  - 每个源按各自的 `schedule_interval` 独立运行，不再统一每小时全部触发
  - RSS / YouTube / Web 等所有源类型均受益

## [1.10.4] - 2026-07-30

### Fixed

- YouTube 频道采集跳过已有视频的字幕提取，大幅减少 Playwright 开销
  - 采集前查询数据库已有 video_id，仅对新视频执行 Playwright 字幕提取
  - 已有视频使用 description 作为内容，单次采集耗时从 30-75 秒降至接近瞬时
  - 新增 `set_existing_video_ids()` 方法和 `existing_video_ids` 参数

## [1.10.3] - 2026-07-30

### Fixed

- 修复调度器与 Worker 之间的竞态条件导致任务永久 PENDING
  - `run_scheduled_collection` 改为逐条 commit，确保 Dramatiq 消息入队前 job 已对 Worker 可见
  - `ingest_source` 找不到 job 时增加 3 次重试（0.5s 退避），不再静默跳过
- 新增 PENDING 孤儿任务自动清理机制
  - `cleanup_orphaned_pending` 将超时 PENDING 标记为 FAILED
  - `cleanup_jobs` 扩展支持 PENDING 状态
  - 调度器每 30 分钟自动执行清理

## [1.10.2] - 2026-05-27

### Fixed

- `next_ingest_at` 字段在采集完成后正确更新 (#122)
  - 修复采集任务完成后 `next_ingest_at` 未更新的 bug
  - 添加 `schedule_interval` 防御性验证（最小值 300 秒）
  - 使用单一时间基准确保 `last_ingested_at` 和 `next_ingest_at` 一致
  - 添加 DEBUG/WARNING 日志便于调试调度问题

## [1.10.1] - 2026-04-06

### Added

- `api.sh` YouTube 源管理支持 (#120)
  - `api.sh sources create --type youtube --url <channel_url>` 创建 YouTube 源
  - `api.sh sources update <id> --url <new_url>` 更新 YouTube 源 URL
  - 自动根据 connector_type 使用 `channel_url`（YouTube）或 `feed_url`（RSS）

### Fixed

- YouTube URL 验证支持多种格式（/channel/ID, /c/NAME, /user/NAME, /@HANDLE）
- YouTube URL 验证支持 `www.` 前缀和协议可选
- `_validate_youtube_source` 返回正确的 `sample_completeness: 0.0`（未分析内容）
- `_test_youtube_source` 移除显式 `warnings=None` 避免 Pydantic 验证错误
- `api.sh sources update` 添加 `check_api_error` 验证 API 响应

### Changed

- `_test_youtube_source` 和 `_validate_youtube_source` 添加完整日志记录
- Admin API 参考文档更新 YouTube 源支持说明

## [1.10.0] - 2026-04-06

### Added

- YouTube 频道字幕采集连接器 (#118)
  - 新增 `TranscriptExtractor` 服务：使用 Playwright 无头浏览器提取字幕
  - 绕过 YouTube timedtext API HTTP 429 限流问题
  - 支持 YouTube Data API v3 获取视频列表（需配置 API Key）
  - RSS Feed 作为 API 不可用时的降级方案
  - 字幕不可用时自动使用视频描述作为内容
  - 随机延迟避免频率限制

- `api.sh` API Keys 管理命令
  - `api.sh api-keys list` 查看 API Keys 配置状态
  - `api.sh api-keys set YOUTUBE_API_KEY <key>` 设置 YouTube API Key
  - `api.sh api-keys get YOUTUBE_API_KEY` 获取 API Key 值

- 配置项新增
  - `youtube_api_key`: YouTube Data API v3 Key
  - `youtube_transcript_timeout`: 字幕提取超时时间（秒）
  - `youtube_transcript_delay_min/max`: 字幕提取延迟范围（秒）

- Docker 镜像集成 Playwright Chromium
  - Worker 镜像包含 Chromium 浏览器
  - 支持无头模式、静音运行

### Changed

- 错误处理改进
  - `TranscriptExtractor` 使用特定异常类型（PlaywrightTimeoutError, PlaywrightError）
  - 日期解析失败日志级别从 DEBUG 改为 WARNING
  - 所有错误日志包含 video_url 上下文

- 移除未使用的配置项（youtube_cookies, youtube_proxy）

## [1.9.0] - 2026-04-03

### Added

- `api.sh` 多环境配置支持
  - 新增环境配置目录：`~/.config/cyber-pulse/environments/`
  - 支持 prod/dev/test 三个独立环境配置
  - 新增命令：`api.sh env current/list/switch`
  - 新增全局选项：`api.sh --env <env> <command>`
  - `api.sh configure --env <env>` 配置指定环境
  - 环境特定默认 URL（dev:8002, test:8001）

### Changed

- 配置文件结构变更
  - 旧：`~/.config/cyber-pulse/config`
  - 新：`~/.config/cyber-pulse/environments/<env>.conf`
  - 首次运行时自动迁移旧配置到 prod.conf

### Fixed

- 配置开发环境时不再覆盖生产环境配置

## [1.8.4] - 2026-04-02

### Fixed

- Issue #112: 修复 ops 模式 upgrade 命令使用 git 操作失败
  - 根因：upgrade 和 rollback 逻辑忽略 `$mode` 变量，总是使用 git 命令
  - 修复：ops 模式下载 tar.gz 部署包，developer 模式使用 git
  - Rollback 逻辑同样根据模式分支处理
  - 临时文件失败时正确清理（避免 /tmp 残留）

## [1.8.3] - 2026-04-02

### Fixed

- Issue #109: 修复升级脚本预检查在 pipefail 模式下误报"服务未运行"
  - 根因：`grep -q` 找到匹配后退出，`docker compose ps` 收到 SIGPIPE
  - 修复：临时禁用 pipefail 进行管道检查
  - 影响脚本：`cyber-pulse.sh` 第 864 行

## [1.8.2] - 2026-04-02

### Fixed

- Issue #107: 修复全文采集成功后 Item 状态死循环问题
  - 根因：`quality_check_item` 不检查 `full_fetch_succeeded` 状态
  - 修复：当 `full_fetch_succeeded=True` 且内容仍不合格时直接 REJECT
  - 确保 MAPPED 状态的数据质量

### Added

- `POST /api/v1/admin/items/fix-stuck-pending`: 数据修复 API
  - 修复卡在 `PENDING_FULL_FETCH` 状态的历史数据
  - 智能处理：内容合格 → 重新检查，内容仍不合格 → REJECT

## [1.8.1] - 2026-04-02

### Fixed

- Issue #102: 修复容器状态检查关键词错误 (`running` → `Up`)
  - Docker Compose v2 输出格式为 `Up X minutes (healthy)`
  - 影响脚本: `cyber-pulse.sh`, `create-backup.sh`, `restore-backup.sh`, `create-snapshot.sh`, `restore-snapshot.sh`
- Issue #103: 修复 ENV_FILE 路径配置不一致
  - 脚本路径从 `$PROJECT_ROOT/.env` 改为 `$PROJECT_ROOT/deploy/.env`
  - 影响脚本: `create-backup.sh`, `restore-backup.sh`, `create-snapshot.sh`, `restore-snapshot.sh`

## [1.8.0] - 2026-04-01

### Added

#### 增量同步 API
- `since` 参数：支持全量同步 (`since=beginning`) 和增量同步 (`since={datetime}`)
- `cursor` 参数：基于 `item_id` 的游标分页，必须与 `since` 配合使用
- `last_item_id` 和 `last_fetched_at`：响应中包含分页状态信息
- 增量同步时按 `fetched_at` 升序排列，无 `since` 时按降序排列

#### URL 变更自动触发采集
- `JobTrigger.URL_UPDATE`：新增触发类型，记录 URL 变更导致的采集
- `update_source` API 自动检测 `feed_url` 变更并触发采集任务
- URL 相同时不重复触发（幂等性）
- 触发失败时返回警告信息

### Changed

- `ItemListResponse` schema：移除 `next_cursor`，改用 `last_item_id` 和 `last_fetched_at`
- Items API 只返回 `MAPPED` 状态的 Item（下游系统可见性控制）

### Fixed

- Issue #97：情报源 URL 变更后需手动触发采集的问题
- 增量同步 API 设计完善，支持下游系统高效数据获取

## [1.7.0] - 2026-04-01

### Added

- **Docker Compose 项目名隔离**：不同环境自动获得独立的容器和数据卷
- **端口偏移机制**：`基础端口 + 环境偏移量`（prod=0, test=+1, dev=+2）
- **脚本自检测**：自动识别开发者/运维者模式，生成正确的项目名和端口配置
- **生产环境安全**：PostgreSQL 和 Redis 端口不再对外暴露

### Changed

- `generate-env.sh` 新增 `detect_mode`、`get_current_env`、`generate_project_name`、`generate_ports` 函数
- `cyber-pulse.sh` 的 `get_current_env` 函数根据运行模式返回正确的默认环境
- `docker-compose.yml` 端口改为变量配置
- `docker-compose.prod.yml` 使用 `ports: !reset []` 确保数据库端口不暴露

### Fixed

- Issue #94: Docker Compose 项目名冲突导致 worktree 覆盖生产环境数据
- 密码同步问题：不同环境共享同一套 Docker volume 导致密码不一致

## [1.6.2] - 2026-03-31

### Added

- `JobTrigger` 枚举：区分 job 触发来源（manual/scheduler/create）
- Job 创建审计：所有采集触发点统一创建 job 记录
- `trigger` 字段：Job 模型和 API 响应新增触发来源字段

### Changed

- **Client DELETE 端点**：从软删除改为硬删除（物理删除）
- **Scheduler job 创建**：`collect_source` 和 `run_scheduled_collection` 创建 job 记录用于审计追踪

### Removed

- `routers/clients.py`：未使用的遗留文件
- `full_fetch_attempted`/`full_fetch_succeeded`：Items API 移除内部字段
- `sources.yaml`：部署包不再包含，改为创建空示例文件
- `revoke_client` 方法：auth.py 中不再使用

### Fixed

- Issue #91: Client 删除改为物理删除
- Issue #92: Scheduler 创建 job 记录用于审计追踪

## [1.6.1] - 2026-03-31

### Added

#### API 参考文档
- `docs/admin-api-reference.md` - 管理 API 参考手册（29 个端点）
- `docs/business-api-reference.md` - 业务 API 参考手册（2 个端点）
- 设计文档和实现计划（`docs/superpowers/specs/`, `docs/superpowers/plans/`）

### Changed

- `api.sh` 移除 `items` 命令（调用不存在的端点）
- `api.sh` 新增 `sources validate` 子命令
- 部署指南改进：一步式清理命令 `docker compose down -v`

### Fixed

- **Worker Redis 连接错误**：`tasks/__init__.py` 导入顺序修复，确保 broker 在任务模块之前初始化
- **RSS 解析失败 (Brotli)**：`http_headers.py` 移除 `br` 编码，httpx 不原生支持 Brotli
- **Jina AI 错误检测**：新增 `JINA_ERROR_PATTERNS` 检测 HTTP 200 响应中的错误消息
- **内容质量误判**：`INVALID_CONTENT_PATTERNS` 修复，避免 "Forbidden" 误匹配正常内容

## [1.6.0] - 2026-03-29

### Added

#### 双模式部署系统
- **开发者模式**：git clone 完整代码，本地构建镜像
- **运维者模式**：下载部署包，远程拉取镜像
- 自动模式检测：基于 `.git` 目录存在性
- 版本动态解析：`APP_VERSION` 环境变量 → `.version` 文件 → 默认值

#### 升级系统
- `cyber-pulse.sh upgrade`：一键升级到最新版本
- 升级前自动创建快照（数据库备份）
- 升级失败自动回滚
- 健康检查验证升级成功

#### CI/CD 增强
- GitHub Actions 自动构建部署包
- 阿里云容器镜像仓库托管
- Docker build-time 版本注入

### Changed

- `install.sh` 支持 `--type ops` 参数一键安装
- `api.sh configure` 支持非交互式参数
- `cyber-pulse.sh deploy` 完成后显示 Admin Key

### Fixed

- Git 检查在运维者模式下改为非阻塞提示
- 测试套件动态读取 `deploy/.env` 配置
- 测试 job_id 格式符合验证规则
- 内容质量测试阈值更新（500 字符、50 词）

### Documentation

- 新增 `docs/developer-deployment-guide.md`
- 新增 `docs/ops-deployment-guide.md`
- 更新 `README.md` 和 `CLAUDE.md` 反映双模式部署

## [1.5.0] - 2026-03-28

### Added

#### 两级全文提取策略
- **Level 1**: httpx + trafilatura 直接抓取（快速，无限制）
- **Level 2**: Jina AI Reader 作为降级方案（20 RPM 限制）
- `FullContentFetchService` 实现两级策略自动切换
- `ContentQualityService` 统一内容质量评估和全文提取触发
- `PENDING_FULL_FETCH` 状态：等待全文提取的 Item

#### Redis 分布式 Rate Limiter
- 使用 Redis Sorted Set (ZSET) 实现滑动窗口算法
- 跨进程/跨容器 Rate Limit 同步
- 解决多 Worker 进程导致的 HTTP 429 问题

#### 自动重试机制
- `retry_pending_full_fetch` 定时任务（每 30 分钟）
- 自动重试卡在 PENDING_FULL_FETCH 状态的 Item
- 任务超时配置：10 分钟（适应 Rate Limiting）

#### Job/Source 生命周期管理
- `JobLifecycleService`: 任务删除、重试、清理
- `DELETE /admin/jobs/{job_id}`: 删除失败任务
- `POST /admin/jobs/{job_id}/retry`: 重试失败任务（最多 3 次）
- `POST /admin/jobs/cleanup`: 清理旧任务
- `POST /admin/sources/cleanup`: 物理删除已删除的源（级联删除 items 和 jobs）
- CLI 命令: `jobs delete/retry/cleanup`, `sources cleanup`
- 完整错误处理：数据库回滚、任务分发失败恢复

### Changed

- 内容质量阈值提升：MIN_CONTENT_LENGTH 500（原 100），MIN_WORD_COUNT 50（新增）
- Item 状态流转优化：NORMALIZED → QUALITY_CHECK → PENDING_FULL_FETCH/MAPPED
- Source 创建后自动触发采集任务

### Fixed

- **asyncio.Lock 事件循环绑定问题**：`asyncio.run()` 每次创建新事件循环导致 Lock 绑定失败
- **多进程 Rate Limit 失效**：threading.Lock 无法跨进程同步，改用 Redis 分布式锁
- **内容质量检查未触发全文提取**：检查顺序调整，先检查内容质量再检查元数据

## [1.4.0] - 2026-03-27

### Added

#### API 架构重构
- Admin API 端点统一到 `/api/v1/admin/` 前缀
- 新增 Jobs API：任务创建、状态查询、历史记录
- 新增 Logs API：日志查询、过滤、导出
- 新增 Clients API：客户端管理、权限控制
- 新增 Diagnose API：系统诊断、健康检查
- OPML 导入/导出支持

#### 数据模型增强
- Job 模型：任务跟踪（type, status, result, error tracking）
- Source 模型新增字段：`consecutive_failures`, `last_error_at`, `last_error_message`, `last_job_id`
- Source 模型全文拉取字段：`needs_full_fetch`, `full_fetch_threshold`, `content_type`, `avg_content_length`, `quality_score`
- Item 模型全文拉取字段：`full_fetch_attempted`, `full_fetch_succeeded`
- Item cursor 格式简化：`item_{uuid8}`（移除时间戳前缀）

#### RSS 采集增强
- 自动触发初始采集：创建源后立即启动采集任务
- OPML 导入后自动触发采集
- HTTP 重定向跟随（301/308）
- 默认 User-Agent 头，避免 403 错误
- 内容质量检测和全文拉取触发

#### 部署优化
- `api.sh` 脚本替代 CLI 工具
- 简化部署命令：`./scripts/api.sh configure`、`./scripts/api.sh diagnose`
- 本地测试环境部署指南

### Changed

- CLI 工具已移除，改用 `api.sh` 脚本
- Unhealthy sources 现在在 diagnose 中可见

### Fixed

- CLI JSON 中文编码问题
- IMPORT job 未触发处理的问题
- 静默失败问题：ingestion 触发失败时添加警告
- `api.sh jobs run` 调用正确的 API 端点
- `api.sh sources create --url` 正确映射到 `config.feed_url`

### Documentation

- SQLAlchemy 2.0 Mapped 迁移设计文档
- 全文拉取混合策略设计文档

## [1.3.0] - 2026-03-22

### Added

#### Documentation
- 完整用户文档体系
  - 快速入门教程 (docs/quickstart.md)
  - 部署指南 (docs/deployment-guide.md)
  - API 使用指南 (docs/api-guide.md)
  - API 参考 (docs/api-reference.md)
  - 安全配置指南 (docs/security-guide.md)
  - 故障排查手册 (docs/troubleshooting.md)
  - 备份与恢复指南 (docs/backup-restore.md)
  - 升级迁移指南 (docs/upgrade-guide.md)
  - 情报源配置示例 (docs/source-config-examples.md)
  - 监控与告警指南 (docs/monitoring.md)

### Fixed
- SSRF 防护 DNS 解析失败时改为 fail closed（防止绕过）
- Docker Compose healthcheck 使用 POSTGRES_USER 环境变量

## [1.2.0] - 2026-03-21

### Added

#### diagnose 命令增强
- `diagnose system` 新增 API 服务健康检查
- `diagnose system` 新增 Dramatiq 任务队列状态检查
- `diagnose sources` 新增 Recent Collection Activity 表格，显示采集状态（Fresh/Recent/Stale/Never）
- `diagnose errors` 新增 Rejection Reason 列，显示 Item 被拒绝的具体原因

#### log 命令增强
- `log export` 命令：导出日志到文件，支持 `--since` 和 `--level` 过滤
- `log clear` 命令：清理旧日志条目，支持 `--older-than` 和确认提示
- `log errors` 和 `log search` 新增 `--format json` 选项，支持 JSON 格式输出

### Fixed
- 修复 `tempfile.mktemp` 已弃用警告，改用 `tempfile.mkstemp`（安全加固）
- 修复 `diagnose system` 静默异常吞没问题，添加日志记录
- 修复 `log clear` 数据丢失风险，改用从文件末尾读取并增大限制
- 修复 `diagnose errors` rejection_reason 类型假设未验证问题
- 更新 `diagnose_system()` 和 `diagnose_errors()` 的 docstring

### Documentation
- 更新 CLI 使用手册（docs/cli-usage-manual.md），添加新命令文档

## [1.1.0] - 2026-03-20

### Added

#### Verification System
- `scripts/verify.sh` - 2-level verification script (Level 1: System Readiness, Level 2: Functional Verification)
- `Makefile` with `verify` and `verify-report` targets
- `sources.yaml` template for verification intelligence sources
- `docs/verification-guide.md` - Usage documentation

### Fixed
- Added `DRAMATIQ_BROKER_URL` environment variable to docker-compose.yml
- Fixed scheduler asyncio event loop issue in `scheduler/main.py`
- Fixed Dockerfile build order for editable install

## [1.0.0] - 2026-03-20

### Added

#### Phase 1: Core Infrastructure
- SQLAlchemy models (Source, Item, Content, ApiClient)
- PostgreSQL database with Alembic migrations
- SourceService for source management
- RSSConnector for RSS/Atom feed collection

#### Phase 2A: Data Processing Pipeline
- ItemService for item lifecycle management
- NormalizationService (content extraction, HTML cleaning, Markdown conversion)
- QualityGateService (metadata integrity, content quality, structure validation)
- ContentService for cross-source deduplication

#### Phase 2B: Multi-Source Collection
- APIConnector for REST API data sources
- WebConnector (trafilatura-based web scraping)
- MediaConnector for YouTube and media platforms
- ConnectorFactory for type-based connector creation

#### Phase 2C: API Service
- FastAPI REST API with API Key authentication
- Content API (incremental pull with cursor)
- Source management API
- Client management API
- Health check endpoint

#### Phase 2D: Scheduling System
- APScheduler for scheduled job management
- Dramatiq task queue with Redis broker
- Worker for async task execution
- Scheduler service with job lifecycle management

#### Phase 2E: Scoring System
- SourceScoreService with three-dimension scoring
- Stability (40%), Activity (30%), Quality (30%)
- Tier evolution based on score changes

#### Phase 2F: CLI Tools
- Typer CLI with 7 command modules
- Interactive TUI with auto-completion
- Source, Job, Content, Client, Config, Log, Diagnose commands

#### Phase 3: End-to-End Integration
- Docker Compose deployment (5 services)
- E2E tests (542 lines, complete workflow)
- Dockerfile with security hardening
- CLI usage manual
- Project summary report

### Security
- Environment variable substitution for sensitive data
- API Key format: `cp_live_{hex32}` (avoids GitHub false positives)
- Production Docker image excludes dev dependencies

### Documentation
- Technical specification (`docs/superpowers/specs/`)
- Implementation plans (`docs/superpowers/plans/`)
- CLI usage manual (`docs/cli-usage-manual.md`)
- Design documents (10 files, progressive loading)

### Testing
- 706 test cases
- Unit tests (~600), Integration tests (~80), E2E tests (~26)
- Core modules coverage ≥ 80%

## [0.1.0] - 2026-03-18

### Added
- Initial project structure
- Basic configuration and dependencies

---

[1.10.1]: https://github.com/cyberstrat-forge/cyber-pulse/releases/tag/v1.10.1
[1.10.0]: https://github.com/cyberstrat-forge/cyber-pulse/releases/tag/v1.10.0
[1.9.0]: https://github.com/cyberstrat-forge/cyber-pulse/releases/tag/v1.9.0
[1.8.4]: https://github.com/cyberstrat-forge/cyber-pulse/releases/tag/v1.8.4
[1.8.3]: https://github.com/cyberstrat-forge/cyber-pulse/releases/tag/v1.8.3
[1.8.2]: https://github.com/cyberstrat-forge/cyber-pulse/releases/tag/v1.8.2
[1.8.1]: https://github.com/cyberstrat-forge/cyber-pulse/releases/tag/v1.8.1
[1.8.0]: https://github.com/cyberstrat-forge/cyber-pulse/releases/tag/v1.8.0
[1.7.0]: https://github.com/cyberstrat-forge/cyber-pulse/releases/tag/v1.7.0
[1.6.1]: https://github.com/cyberstrat-forge/cyber-pulse/releases/tag/v1.6.1
[1.6.0]: https://github.com/cyberstrat-forge/cyber-pulse/releases/tag/v1.6.0
[1.5.0]: https://github.com/cyberstrat-forge/cyber-pulse/releases/tag/v1.5.0
[1.4.0]: https://github.com/cyberstrat-forge/cyber-pulse/releases/tag/v1.4.0
[1.3.0]: https://github.com/cyberstrat-forge/cyber-pulse/releases/tag/v1.3.0
[1.0.0]: https://github.com/cyberstrat-forge/cyber-pulse/releases/tag/v1.0.0
[0.1.0]: https://github.com/cyberstrat-forge/cyber-pulse/releases/tag/v0.1.0
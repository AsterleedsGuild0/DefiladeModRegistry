# Portal 与投稿 API 设计

v1.1 设计稿。门户仅管理社区 Registry，不接管玩家的自定义源。支持 GitHub、本地 ZIP 与 Nexus 辅助投稿。

## 1. 用户体验

访客浏览公开索引与规范；GitHub 登录作者可注册、上传新版、查看自己的审核状态；维护者查看全部候选、审核、重试、撤销。GitHub 直接 PR 与门户投稿统一生成候选，均不得直接发布。

页面：/mods、/submit、/dashboard、/submissions/:id、/admin/reviews、/admin/sync、/admin/storage。提交分三步：选择来源→自动扫描预填→确认信息和授权。扫描失败可补充字段，但不得跳过文件与授权审核。

## 2. API 合同

所有写请求需认证、CSRF 防护、服务端权限校验和限流；返回 JSON。异步任务返回 202 与 submissionId/jobId；客户端轮询，指数退避。

| 方法与路径 | 输入、输出及约束 |
|---|---|
| POST /api/discover | type,url,fileId? → jobId；GitHub 进入扫描，Nexus 只登记元数据 |
| GET /api/jobs/:id | status,metadata,errors；仅本人或维护者 |
| POST /api/uploads | filename,size,sha256,nexusJobId? → uploadId,putUrl,expiresAt；按 07 限制预留配额 |
| POST /api/uploads/:id/complete | 核对归属、有效期、对象及大小；提交冻结任务，不信任客户端哈希 |
| POST /api/submissions | source,metadata,uploadId 或 discoveryId,permissionClaim → submissionId,PR URL；核对归属及冻结对象 |
| GET /api/submissions/:id | 状态、脱敏报告、PR 链接；仅本人或维护者 |
| POST /api/proposals/:id/resume | 仅任务所有者恢复已固定提交的 PR；撤销申请仍需管理员重新验证 |
| POST /api/admin/reviews/:id | decision,reportHash,reason；审批绑定具体候选，无权自批 |
| POST /api/admin/sync | modId → jobId；触发可信 workflow |
| POST /api/admin/revoke | scope,reason 及对应发布标识或哈希 → jobId；按 02 撤销 |

错误格式：{code,message,requestId}。400 参数错误；401 未登录；403 无权限；404 不存在；409 状态冲突；413 文件超限；429 限流；503 服务不可用。写接口接受 Idempotency-Key，并按用户与操作去重。

## 3. 上传时序

1.  GitHub OAuth 登录，使用稳定数字用户 ID；服务端检查账户及作者关系。
2.  创建上传会话，原子预留用户配额；生成随机 staging key 与短期 PUT URL（建议10分钟）。
3.  浏览器直接上传 R2；Worker 不中转 ZIP。CORS 仅允许对应环境的门户域名及所需方法/头。
4.  完成接口 HEAD 初检；可信暂存任务限量流式读取并计算实际哈希，写入独立不可覆盖的冻结对象，完成后释放或结算预留。扫描和发布角色只读冻结对象，审批绑定该对象摘要。失败或过期会话回收预留和临时对象。
5.  GitHub App 创建独立分支及 PR，记录投稿者 ID、候选 ID、来源与授权摘要；不得把 URL 凭证写入 Git。
6.  可信工作流扫描并回写脱敏报告；维护者批准后发布。

预签名 PUT 并非一次性凭证，且不能仅依靠声明大小保证硬配额。必须限制签发次数、并发及总预留，核验实际对象并清理超限对象；若需要严格上传前字节上限，应另行验证支持该约束的上传网关方案。

## 4. 身份与持久化

Auth.js GitHub OAuth；会话 Cookie Secure/HttpOnly/SameSite；管理员由受保护的 GitHub 数字 ID allowlist 决定，敏感操作重新验证。GitHub App 仅安装目标仓库，投稿和管理任务分开授权。关闭版本预览 URL，测试 Worker 不注入生产凭证。门户不具备正式桶写权限及发布签名私钥。

GitHub 存正式数据及 PR 状态；私有 R2 存上传及报告。D1 的 `sessions` 用于撤销登录，`jobs` 记录状态、归属和上传预留，`requests` 按用户、操作、幂等键去重。升级前应用 `0002_recovery.sql`。成功结果保留 24 小时；失败释放租约，异常中断 2 分钟后可用原键和相同内容接管任务。创建分支前固定提交 SHA；任务详情核对远端 PR，若中断可点击「核对并继续创建 PR」。提交变化或存在多个匹配 PR 时须人工核实。保留策略及个人数据删除流程上线前确认。

## 5. 部署

在 `apps/portal` 通过 OpenNext 构建 Workers 与静态 Assets。运行时获取公开索引，元数据更新无需重建站点。默认部署测试 Worker，`--env production` 选择独立生产 Worker。仅从受保护分支部署生产；D1、入口桶、OAuth App、扫描密钥及 GitHub Environment 均分环境隔离。分发域名独立于门户，门户停机不影响客户端验签和下载。

## 6. M4 测试部署

使用 Node 24，在 `apps/portal` 执行 `npm ci`、`npm run db:local`、`npm run dev`。本地使用 Wrangler 模拟 D1 和 R2；未配置登录时仅开放公开页面。检查：`npm run check`、`npm test`、`npm run build:worker`、`npm run preview`。真实预签名 URL 指向云端桶，直传和扫描联调用已部署的测试 Worker，不混用本地桶和云端桶。

1. `npx wrangler login`，执行 `npx wrangler d1 create defilade-portal-test`，把返回的 `database_id` 填入 `wrangler.jsonc` 对应 `d1_databases` 项，保留绑定名 `DB`。执行 `npx wrangler r2 bucket create defilade-intake-test`；如改名，同步调整 `INTAKE.bucket_name`、`PORTAL_BUCKET` 和 Actions 变量。
2. 执行 `npx wrangler d1 migrations apply DB --remote`。按下表用 `npx wrangler secret put 变量名` 配置敏感值；非敏感值可写入对应环境的 `vars`。本地开发变量放入不提交的 `.env.local`。变量不加 `NEXT_PUBLIC_`。
3. `npm run build:worker` 后执行 `npm run deploy`。核对 Worker 域名、OAuth 回调及桶 CORS，按下文进行联调。
4. 生产重新创建 `defilade-portal` 数据库、`defilade-intake` 桶，将 ID 写入 `env.production.d1_databases`。远端迁移和 Secret 命令增加 `--env production`，构建后执行 `npm run deploy -- --env production`。发布前核对绑定，勿将测试数据复制到生产。

| 功能 | 变量与约束 |
|---|---|
| 登录 | `AUTH_URL` 为门户 origin，`AUTH_SECRET` 为独立随机值，`AUTH_GITHUB_ID`、`AUTH_GITHUB_SECRET` 对应 OAuth App；回调 `/api/auth/callback/github` |
| 存储 | D1 绑定 `DB`，私有 R2 绑定 `INTAKE`，不绑定冻结桶和正式桶；建表与升级由 `migrations/` 管理 |
| 用户权限 | `PORTAL_ADMIN_IDS` 只填受信任的 GitHub 数字 ID，逗号分隔；敏感写操作须在登录后 15 分钟内执行 |
| 投稿 App | `SUBMISSION_APP_ID`、`SUBMISSION_INSTALLATION_ID`、`SUBMISSION_APP_KEY_B64`（私钥 PEM 整体 Base64）；仅目标仓库 Contents、Pull requests 读写，不能绕过保护分支 |
| 工作流 App | `TASK_APP_ID`、`TASK_INSTALLATION_ID`、`TASK_APP_KEY_B64`；独立安装，Actions 写入、Contents 和 Pull requests 读写；仅允许对受保护仓库发起任务与撤销 PR，不授予合并豁免 |
| 目录 | `REGISTRY_URL` 为公开目录 HTTPS 基址，`PORTAL_ENV` 取 `test` 或 `production` |
| 上传 | `R2_ACCOUNT_ID`、`PORTAL_BUCKET`、`PORTAL_R2_ACCESS_KEY_ID`、`PORTAL_R2_SECRET_ACCESS_KEY` 仅访问独立私有入口桶，不得访问冻结、签名和分发桶。CORS 仅允许门户 origin 的 PUT、Content-Type；`uploads/`、`started/` 设置至少 5 天生命周期，`results/` 至少保留至投稿完成 |
| 扫描验证 | `SCAN_PUBLIC_B64` 使用对应入口环境专用的 Ed25519 公钥，不能复用 M3 发布审批密钥 |

在 GitHub 仓库变量设置 `PORTAL_TASK_BOT_ID` 为工作流 App 的 **bot 用户数字 ID**，不是安装 ID。保护 `intake-test` 与 `intake-production` 两个 GitHub Environment，仅允许 main。变量：`R2_ACCOUNT_ID`、`PORTAL_BUCKET`、`R2_STAGING_BUCKET`；Secrets：入口桶的 `PORTAL_R2_ACCESS_KEY_ID`、`PORTAL_R2_SECRET_ACCESS_KEY`，仅限暂存桶的 `R2_ACCESS_KEY_ID`、`R2_SECRET_ACCESS_KEY`，以及通过 `tools.review keygen` 独立生成的 `SCAN_PRIVATE_B64`。容器不继承这些变量。

作者流程：选 GitHub 仓库（最新稳定版须有唯一 ZIP）或本地 ZIP → 受限任务重新计算摘要并离线检查 → 签名回传身份、版本、风险摘要 → 确认再分发权 → 创建来源 PR。上传完成接口只负责初检和派发，浏览器按 jobId 退避轮询。请求使用独立 UUID 作为 `Idempotency-Key`。上传会话 10 分钟，两项并发、每人每天 256 MiB，超时预留在新申请时回收。

维护者可查阅记录、绑定报告摘要与 PR 提交初审、手动同步已登记 GitHub 来源，以及发起撤销 PR。初审通过不会自动合并或分发；仍须独立核实授权、写入正式发布记录并通过 [M3](04-security-review.md#8-m3-操作手册)。上线前以两个独立 GitHub 账号验证归属、越权、回调与拒绝自审，核对 R2 CORS 和过期回收，演练超时、上传替换、重复提交和关闭 PR。

排队最多等待 4 天，收到 Actions 开始信号后单独计时 1 小时。签名结果写入后 3 天内可提交，已进入 PR 审核的候选不受此期限限制。达到存储暂停阈值时不派发新的 GitHub 包下载，详见 [M6 运维配置](05-implementation-plan.md#m6-存储巡检与回收)。

## 7. M5 来源发现

手动同步和填写已登记模组 ID 的 GitHub 投稿均使用 `sync.assetPattern`，并核对仓库数字 ID。新登记不指定筛选规则，要求最新稳定版只有一个符合大小限制的已上传 ZIP。

启用仓库 Issues。`discover.yml` 每 6 小时检查 `main` 上 `automatic`、`assisted` 的 GitHub 来源，也可手动运行。只读取公开仓库和最新稳定 Release 元数据，按 `sync.assetPattern`（区分大小写的 glob）筛选唯一合规 ZIP。已投稿或已发布的附件跳过；机器人按注册 ID、仓库 ID、附件 ID 创建候选 Issue，已关闭的候选不重开。运行日志按来源记录检查结果；上游失败不影响其他来源，失败任务由 Actions 通知。核实授权及附件身份后单独发起投稿；Issue 不能触发下载、审批或发布。

Nexus 投稿填写模组主页和文件 ID，上传有权分发的原始 ZIP。默认只从地址提取游戏和模组 ID，不联系 Nexus。仅在平台授权后配置 Worker Secret `NEXUS_API_KEY` 和变量 `NEXUS_GAME_DOMAINS`（逗号分隔游戏域），允许读取对应游戏的模组与主文件元数据，预填名称、作者及简介。省略文件 ID 时要求唯一首选主文件 ZIP。来源任务仅本人可在 10 分钟内关联上传。API 元数据不证明 ZIP 内容、游戏兼容性或转载许可，维护者须核对原始链接、文件 ID、版本与授权。没有自动下载或自动发布路径。

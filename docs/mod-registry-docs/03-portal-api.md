# Portal 与投稿 API 设计

v1.1 设计稿。门户仅管理社区 Registry，不接管玩家的自定义源。GitHub 和本地 ZIP 先上线，Nexus 接口在 M5 按授权开放。

## 1. 用户体验

访客浏览公开索引与规范；GitHub 登录作者可注册、上传新版、查看自己的审核状态；维护者查看全部候选、审核、重试、撤销。GitHub 直接 PR 与门户投稿统一生成候选，均不得直接发布。

页面：/mods、/submit、/dashboard、/submissions/:id、/admin/reviews、/admin/sync、/admin/storage。提交分三步：选择来源→自动扫描预填→确认信息和授权。扫描失败可补充字段，但不得跳过文件与授权审核。

## 2. API 合同

所有写请求需认证、CSRF 防护、服务端权限校验和限流；返回 JSON。异步任务返回 202 与 submissionId/jobId；客户端轮询，指数退避。

| 方法与路径 | 输入、输出及约束 |
|---|---|
| POST /api/discover | type,url → jobId；仅允许 GitHub/Nexus 规范地址 |
| GET /api/jobs/:id | status,metadata,errors；仅本人或维护者 |
| POST /api/uploads | filename,size,sha256 → uploadId,putUrl,expiresAt；按 07 限制预留配额 |
| POST /api/uploads/:id/complete | 核对归属、有效期、对象及大小；提交冻结任务，不信任客户端哈希 |
| POST /api/submissions | source,metadata,uploadId 或 discoveryId,permissionClaim → submissionId,PR URL；核对归属及冻结对象 |
| GET /api/submissions/:id | 状态、脱敏报告、PR 链接；仅本人或维护者 |
| POST /api/admin/reviews/:id | decision,reportHash,reason；审批绑定具体候选，无权自批 |
| POST /api/admin/sync | modId → jobId；触发可信 workflow |
| POST /api/admin/revoke | scope,reason 及对应发布标识或哈希 → jobId；按 02 撤销 |

错误格式：{code,message,requestId}。400 参数错误；401 未登录；403 无权限；404 不存在；409 状态冲突；413 文件超限；429 限流；503 服务不可用。写接口接受 Idempotency-Key，并按用户与操作去重。

## 3. 上传时序

1.  GitHub OAuth 登录，使用稳定数字用户 ID；服务端检查账户及作者关系。
2.  创建上传会话，原子预留用户配额；生成随机 staging key 与短期 PUT URL（建议10分钟）。
3.  浏览器直接上传 R2；Vercel 不中转 ZIP。CORS 仅允许正式门户域名及所需方法/头。
4.  完成接口 HEAD 初检；可信暂存任务限量流式读取并计算实际哈希，写入独立不可覆盖的冻结对象，完成后释放或结算预留。扫描和发布角色只读冻结对象，审批绑定该对象摘要。失败或过期会话回收预留和临时对象。
5.  GitHub App 创建独立分支及 PR，记录投稿者 ID、候选 ID、来源与授权摘要；不得把 URL 凭证写入 Git。
6.  可信工作流扫描并回写脱敏报告；维护者批准后发布。

预签名 PUT 并非一次性凭证，且不能仅依靠声明大小保证硬配额。必须限制签发次数、并发及总预留，核验实际对象并清理超限对象；若需要严格上传前字节上限，应另行验证支持该约束的上传网关方案。

## 4. 身份与持久化

Auth.js GitHub OAuth；会话 Cookie Secure/HttpOnly/SameSite；管理员由受保护的 GitHub team/ID allowlist 决定，敏感操作重新验证。GitHub App 仅安装目标仓库，最小权限；投稿 App 与管理任务凭证建议分开。Vercel Preview 不注入生产凭证。门户不具备正式桶写权限及签名私钥。

GitHub 存正式数据及 PR 状态；私有 R2 存上传及报告。托管 KV/数据库持久化会话、任务、配额、限流和幂等键；原子处理预留、完成、过期回收，重复请求不得重复扣费或生成候选。保留策略及个人数据删除流程上线前确认。

## 5. 部署

Monorepo apps/portal 为 Vercel Root Directory；运行时获取索引，纯元数据变更不触发网站重建。环境变量仅服务端读取：OAuth 凭证、GitHub App 凭证、staging scoped token、会话密钥。生产部署只来自受保护分支。Vercel Hobby 适用性及实际额度待确认。

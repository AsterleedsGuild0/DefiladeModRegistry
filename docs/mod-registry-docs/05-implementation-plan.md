# 实施计划与验收清单

v1.1 设计稿

## 1. 里程碑

| 阶段 | 交付 | 验收 |
|---|---|---|
| M0 协议冻结 | Schema、真实包样本、授权策略、唯一签名方案 | Go/Python 共用向量通过，ID、版本和安装规则一致 |
| M1 本地发布 | 独立仓库、PR 校验、CLI、签名索引 | 无门户可从测试记录生成可信快照 |
| M2 客户端闭环 | R2、Go 接入、缓存与迁移 | DFL/SE 安装、更新、卸载；自定义源二次确认和旧状态兼容 |
| M3 公开发布门槛 | 冻结、隔离扫描、人工审批、撤销、密钥恢复 | 通过 04 演练及下方适用验收项后方可公开接收投稿 |
| M4 门户 | Workers + OpenNext、D1、R2、GitHub 登录、GitHub 与本地 ZIP 投稿 | 无 Git 操作完成投稿，配额和越权测试通过 |
| M5 同步 | GitHub 定时发现、Nexus 辅助投稿 | 上游变更只生成候选；未授权不自动获取、分发 |
| M6 运维优化 | 自动 GC、成本优化与告警 | 有效快照和共享对象不被误删 |

M0～M2 仅内部测试。公开前需有基本配额、监控、备份及手工清理流程。

## 2. 工程任务

-   [ ] 创建仓库、保护分支、CODEOWNERS、PR 模板与安全报告入口。
-   [ ] 建立 sources/releases/permissions/revocations 目录及 JSON Schema；生成器拒绝非法数据。
-   [ ] 实现 Provider、ZIP Inspector、DFL/SE 适配器、作者 CLI。
-   [ ] 创建 R2 staging/packages/registry 桶、分离 Token、域名及缓存策略。
-   [ ] 分环境创建 Workers、D1 和私有 R2 入口桶；应用迁移、配置 OAuth 回调、Secrets 与 CORS，验证并发预留及重复投稿。
-   [ ] 实现可信获取、冻结对象、隔离扫描、结构化报告、人工审批及幂等发布。
-   [ ] 实现签名索引、客户端缓存、下载校验、安全安装与本地版本记录。
-   [ ] 实现门户登录、权限、三类投稿、上传会话及限额、管理后台。
-   [ ] 实现定时检查、失败退避、主动通知、授权管理、撤销及 GC。

## 3. CI 工作流

  文件              触发与职责
  ----------------- ----------------------------------------
  validate-pr.yml   PR：无密钥 Schema 与变更范围检查
  discover.yml      schedule/dispatch：上游候选发现
  stage.yml         可信任务：下载/冻结暂存对象
  scan.yml          隔离环境：静态检查与报告
  publish.yml       受保护审批：复核、上传、签名、更新入口
  cleanup.yml       定时：引用分析、暂存清理、预算报告

发布使用全局 concurrency 且不取消运行中的发布；互斥不等于可靠队列。合并、定时或手动触发时均按 01 对账全部待发布和撤销记录，候选任务独立幂等。GitHub Actions 调度不是实时 SLA，记录 lastCheckedAt、lastSuccessfulSync、errorCode 并告警。门户只触发任务，不执行长时间扫描。

## 4. 上线验收矩阵

客户端还须覆盖 06～08 的回归场景，尤其是同版本换包、缓存命中撤销、自定义源取消确认、备份导入和跨源冲突。发布器模拟并发触发丢失、入口更新失败和回写失败，下一轮应补齐且不重复发布。

  场景            通过条件
  --------------- ------------------------------------------
  本地 ZIP 投稿   私有直传→报告→人工批准→R2 下载
  GitHub 地址     正确选择 Release asset，不误用源码 ZIP
  Nexus 地址      元数据预填；未授权不自动下载或发布
  直接 PR         与门户相同审批门禁
  新版本失败      旧版本仍可安装
  文件篡改        哈希不符拒绝发布及安装
  索引异常        签名、过期、回滚检查失败时拒绝新安装
  权限攻击        普通作者无法编辑他人模组或发布
  门户宕机        管理器仍可读取 R2，PR 仍可投稿
  撤销            新索引禁止下载，CDN 清理并提示已安装用户
  预算超限        暂停非必要获取、保留现有分发

## 5. 运营手册

每日查看失败同步、待审队列及存储；每周检查病毒库与规则更新、授权变更及孤立文件；每月演练索引恢复和凭证轮换。备份 Git 元数据、根信任材料及不可重获的第三方 ZIP（独立私有备份，计入成本）。删除前 dry-run 并输出引用清单；撤销例外需立即处理。监控 Workers CPU、请求数、D1 读写行数、R2 请求及存储，设置费用告警。先验证免费套餐能否容纳 Worker 压缩包和动态请求 CPU，再决定是否升级；Actions 单独核算。

## 6. 待确认决策

游戏标识、真实样本集、作者身份核验、Nexus API/站外授权、许可证范围、存储预算、域名、维护者名单、签名实现与密钥保管、D1 数据保留周期。客户端为 Go，安装限制以 07 为准。

## 7. 参考资料（实现时复核）

-   CKAN/NetKAN：https://github.com/KSP-CKAN/NetKAN-Infra
-   Thunderstore：https://wiki.thunderstore.io/mods/creating-a-package
-   TUF：https://theupdateframework.org/
-   GitHub Actions 安全：https://docs.github.com/en/actions/security-for-github-actions
-   R2 文档：https://developers.cloudflare.com/r2/
-   Nexus API 政策：https://help.nexusmods.com/article/114-api-acceptable-use-policy
-   Workers 与 Next.js：https://developers.cloudflare.com/workers/framework-guides/web-apps/nextjs/
-   D1 迁移：https://developers.cloudflare.com/d1/reference/migrations/

这些是设计参考入口，本次文档编写未重新验证平台最新政策或实际部署。

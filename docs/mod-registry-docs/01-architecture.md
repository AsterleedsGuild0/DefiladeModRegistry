# Mod Registry 总体技术设计

版本：v1.1 设计稿 | 2026-12-31

## 1. 目标与边界

为现有 Go 管理器新增可停用的 DFL/DefiladeSE 社区 Registry，不替代内置官方源、自定义 `mods.json` 或本地导入。只有社区渠道使用本平台审核与签名；自定义源添加、改址和重新启用须二次确认风险。玩家无需登录。详见 [客户端接入](06-manager-integration.md)、[安装包规范](07-package-spec.md)、[兼容与迁移](08-compatibility.md)。

支持 GitHub PR 与 Cloudflare Workers 门户投稿；经授权的上游 ZIP 统一镜像到 R2。首版每次发布仅一个主包，不做评分、评论、复杂依赖求解、增量包、自动审批或独立常驻服务。

## 2. 架构与职责

  组件              职责
  ----------------- -------------------------------------------------------
  GitHub Registry   唯一正式元数据源、PR、版本记录、授权及审计
  Workers + OpenNext  GitHub 登录、投稿、上传签名、审核界面；不持有发布密钥
  Cloudflare D1       会话、任务、配额、限流、幂等记录；不参与客户端下载
  GitHub Actions    发现、获取、扫描、审批后发布、回收
  R2 staging        私有待审核文件、短期保留
  R2 packages       公开不可变 ZIP，SHA256 寻址
  R2 registry       签名索引、快照、公开图标
  Manager           验证索引、本地搜索、下载校验、复用安装器

数据流：PR/Portal → 注册候选 → Provider 获取 → 私有暂存 → 隔离扫描 → 人工审批 → 发布器 → R2 → Manager。门户故障不影响已发布文件及直接 PR。

## 3. 来源适配

-   GitHub：解析仓库 URL，读取 `registry.json`、LICENSE、Release assets；没有投稿清单时人工补齐。不得执行仓库代码；源码 ZIP 不等于安装包。验证许可证及二进制分发范围。
-   Nexus：解析 game domain、mod ID，合法获取元数据；按主文件、稳定渠道及兼容版本选择候选。默认 assisted/author-push，只有确认平台及作者授权才启用自动下载。保留原始链接及 file ID。
-   本地：作者直传原始 ZIP；识别 DFL/SE 原生包，外置投稿信息不能替代原生清单。直接 PR 可引用已签发且绑定投稿者的暂存上传 ID，不提交 ZIP 或签名 URL 到 Git。

Provider 接口：discover(source) → candidates；resolve(candidate) → artifacts；fetch(artifact) → staged object。所有结果进入同一审核器。

## 4. 仓库布局

建议单独建立 `DefiladeModRegistry` 仓库，以下路径均相对该仓库。`DefiladeBundle` 保留 Go 客户端、内置信任配置和现有官方源；两个仓库的发布权限分离。

``` text
apps/portal/
registry/sources/{nexus,github,local}/
registry/releases/<mod-id>/
registry/authors/
registry/permissions/   # 仅公开授权摘要
registry/revocations/
packages/schemas/
tools/{providers,inspectors,validators,scanners,publisher}/
security/{policies,yara-rules,trusted-keys}/
tests/
.github/workflows/
```

私人授权证据与扫描原始日志放私有存储，Git 仅记录引用及摘要。生成索引不接受人工直接编辑。

## 5. 生命周期与一致性

候选状态：submitted → staged → scanning → review_required → approved → publishing → published；旁路 rejected、failed、revoked。审批绑定候选 ID、源记录 commit、文件哈希、规则版本及报告哈希。任何变化使审批失效。新版本失败不影响旧版本。

审批后合并正式 Release 记录，记录审批对应的源 commit 和文件摘要。合并只代表待分发。串行发布器读取保护分支固定 commit，对账全部已批未发布项和撤销项，复核审批与冻结对象 → 上传 CAS 文件 → 上传不可变快照 → 最后切换签名入口 → 记录结果。客户端只认生效入口。入口成功但回写失败时按当前可信快照补记，不能重复分配 sequence。入口失败保留旧版本；孤立对象由 GC 延迟处理。回滚发布更高 revision 的旧内容，不降低 revision；不得恢复已撤销文件。

## 6. 运行与成本

默认建议：GitHub 每6小时、Nexus 每12小时检查；客户端启动及30分钟刷新；暂存3天（待审可续期）、无引用对象7天后回收、保留最近2个可用版本。预算8GB告警、9GB暂停非必要镜像；这些是运营阈值而非硬性免费额度。自定义域名提供 CDN，入口短缓存60秒、不可变文件长缓存。GC 必须考虑仍有效的历史快照、审核任务及共享哈希。

## 7. 决策与未决项

Next.js/TypeScript 通过 OpenNext 部署到 Workers，静态文件使用 Workers Assets。门户通过 D1 绑定原子预留配额、去重并追踪任务，通过 R2 绑定检查私有入口对象；浏览器使用短期 S3 签名直传。Python 扫描与签名发布保留在 GitHub Actions。Git 是正式元数据唯一来源，管理器直接访问 R2 分发域名，不依赖门户登录、Workers 或 D1。Nexus 授权、域名、预算及真实包样本待确认。

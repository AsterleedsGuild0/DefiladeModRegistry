# 从空环境到第一次测试发布

先跑 **本地 → 签名发布 → 管理器**。不需要先部署门户、配置 GitHub App 或开通 Nexus。下文命令使用 PowerShell，默认在 `DefiladeModRegistry` 根目录。仅操作 `test`，不打 tag。测试和生产隔离的是桶、数据库和密钥，**两个发布环境读取同一个 main**。本仓库公开，测试记录也会公开；不要把虚构授权、私有地址、凭据或不打算发布的测试模组合入 main。

## 1. 不需要云账号的检查

准备 uv、Node 24；Go 仅用于跨仓库验证。Docker 与 ClamAV 在 GitHub Actions 中构建和运行，本地无镜像可跳过容器用例。

```powershell
cd D:\01-WorkSpace\DefiladeModRegistry
uv sync --locked --group scan
# 有 Go 且管理器仓库在相邻目录时才设置以下两行
$env:GO_INTEROP = '1'
$env:MANAGER_REPO = (Resolve-Path ..\DefiladeBundle).Path
uv run --locked --group scan python -m unittest discover -s tests -v
cd apps\portal
npm ci
npm run db:local
npm test
npm run check
npm run build:worker
npm run preview
```

验收：无失败；启用互操作时有 `TestSignedRegistry` 通过。打开预览输出的地址和 `/mods`，未配置登录时只浏览，未发布时允许目录为空。Ctrl+C 退出后 `cd ../..`。Windows 的 OpenNext 构建遇到平台问题可用 WSL。不要用本地模拟桶验证云端预签名上传。

## 2. 建立测试资源

1. [Registry 仓库](https://github.com/AsterleedsGuild0/DefiladeModRegistry/settings) 启用 Actions 和 Issues。保护 `main`：要求 PR、独立 Review、必需检查 `validate`，禁止 App 绕过。若检查尚不可选，先跑一条 PR。重点保护工作流和发布脚本。至少准备两个不同账号：A 可以是模组作者及扫描发起人，B 是独立发布人，不是该模组作者。环境审批禁止自批时还要安排有资格批准 B 部署的人。
2. Cloudflare → R2，建立下表的桶。前三个足够测试手动发布。目录、安装包各绑定独立的公开 HTTPS 基址；可用测试域名，生产用自定义域名。禁用 `/metadata/timestamp.json` 缓存，不要给整个目录设置长缓存。`R2_ACCOUNT_ID` 是 Cloudflare 账号 ID，不是 Zone ID。S3 凭据来自 R2 API Token 的 Access Key ID / Secret Access Key，不是 Cloudflare 全局 API Key。

| 示例桶名 | 变量 | 可见性与用途 |
|---|---|---|
| `defilade-staging-test` | `R2_STAGING_BUCKET` | 私有，原包、冻结副本、扫描和审批证据 |
| `defilade-registry-test` | `R2_REGISTRY_BUCKET` | 公开只读，目录、根、快照，对应 `REGISTRY_URL` |
| `defilade-packages-test` | `R2_PACKAGES_BUCKET` | 公开只读，ZIP，对应 `PACKAGES_URL` |
| `defilade-intake-test` | `PORTAL_BUCKET` | 私有，门户上传、状态及结果 |

3. [Repository variables](https://github.com/AsterleedsGuild0/DefiladeModRegistry/settings/variables/actions) 添加 `RELEASE_MAINTAINER_IDS`（允许提交正式记录的 GitHub 数字 ID，逗号分隔）。查询 ID：`gh api users/用户名 --jq .id`。门户启用后再填 `PORTAL_TASK_BOT_ID`，它是任务 App 的 bot 用户 ID：`gh api 'users/应用短名[bot]' --jq .id`。`M3_RELEASE_APPROVED`、`R2_RENEW_SCHEDULE`、`R2_CLEANUP_SCHEDULE` 初始留空。

## 3. 密钥：只生成一次，按环境独立保管

在可信电脑上用全新私有目录。下例把密钥放在仓库外；保护目录权限，保留安全备份。`root.pem` 离线保管，不上传，包括 GitHub Secrets。不要重新生成同一已发布环境的信任根，换根按[轮换手册](04-security-review.md)操作。

```powershell
$k = Join-Path $HOME 'defilade-test-keys'
New-Item -ItemType Directory -Path $k -ErrorAction Stop | Out-Null
uv run --locked python -m tools.registry init "$k/tuf"
uv run --locked python -m tools.review keygen
if ($LASTEXITCODE -ne 0) { throw 'keygen failed' }
Move-Item scan.pem "$k/release-scan.pem"
function B64File($file) { [Convert]::ToBase64String([IO.File]::ReadAllBytes($file)) }
B64File "$k/tuf/root.json"
```

- `root.json` 整个文件编码结果是公开 `TUF_ROOT_B64`，Registry 扫描、发布、续签和管理器必须一致。
- `keygen` 输出的 `SCAN_PUBLIC_B64` 填在 **发布** 环境；`release-scan.pem` 内容已是 Base64，原样填到 **扫描** 环境 `SCAN_PRIVATE_B64`，不要二次编码。可用 `Get-Content -Raw "$k/release-scan.pem" | Set-Clipboard`，粘贴后清空剪贴板并避免剪贴板同步。
- `targets.pem`、`snapshot.pem`、`timestamp.pem` 分别对完整文件做单行 Base64，例如 `B64File "$k/tuf/targets.pem" | Set-Clipboard`，填入相应的 `TUF_TARGETS_B64`、`TUF_SNAPSHOT_B64`、`TUF_TIMESTAMP_B64`。仅发布和续签需要这三项。
- 门户启用时再运行一次 `tools.review keygen`，将新 `scan.pem` 移到 `$k/intake-scan.pem`；新公钥给 Worker，新私钥给 `intake-test`。两对密钥不可混用。生产另建整套。

## 4. GitHub Environments 配置对照

[Registry → Settings → Environments](https://github.com/AsterleedsGuild0/DefiladeModRegistry/settings/environments) 先建 `scan-test` 和 `test`，其余按需。限制部署分支为 `main`，`test` 配独立审批。每行独立配置，各环境不会自动互相继承。表中简写：

- **三桶** = `R2_STAGING_BUCKET`、`R2_REGISTRY_BUCKET`、`R2_PACKAGES_BUCKET`，只写桶名。
- **R2 凭据** = `R2_ACCESS_KEY_ID`、`R2_SECRET_ACCESS_KEY`。每行独立签发。**入口凭据** = `PORTAL_R2_ACCESS_KEY_ID`、`PORTAL_R2_SECRET_ACCESS_KEY`，仅入口桶。
- **签名三项** = 上节的三个在线 TUF Secrets。每个环境还要在 Variables 配置 `R2_ACCOUNT_ID`。

| 环境 | 其他 Variables | Secrets | R2 权限目标 |
|---|---|---|---|
| `scan-test` | 三桶、`TUF_ROOT_B64` | R2 凭据、`SCAN_PRIVATE_B64`（发布扫描） | 暂存读写，目录和安装包只读 |
| `test` | 三桶、`TUF_ROOT_B64`、`SCAN_PUBLIC_B64`（发布扫描）、`REVIEWER_IDS`（含 B，数字 ID 逗号分隔） | R2 凭据、签名三项 | 暂存读取并写 `reviews/`，目录和安装包读写 |
| `intake-test` | `PORTAL_BUCKET`、`R2_STAGING_BUCKET` | 入口凭据、R2 凭据、`SCAN_PRIVATE_B64`（门户扫描） | 入口读写；另一对只读写暂存桶 |
| `renew-test` | `R2_REGISTRY_BUCKET`、`TUF_ROOT_B64`、`R2_RENEW_ENABLED=true` | R2 凭据、签名三项 | 仅目录读写 |
| `cleanup-test` | 三桶、`PORTAL_BUCKET`、`R2_CLEANUP_APPLY=false`，可选 `R2_OTHER_BUCKETS`（逗号分隔） | R2 凭据 | 首次只读列举及读取所有参与桶；启用写入前见[回收手册](05-implementation-plan.md#m6-存储巡检与回收) |

**权限限制：** 当前扫描程序使用一对 S3 凭据访问三桶。若 R2 控制台不能为同一凭据分配不同桶的读写权限，不能靠填写多个同名变量解决。只用独立、无生产数据的测试桶演练；生产需先落实受限代理或分凭据改造，不给扫描器正式桶写权限。

哈希封禁前还须在 `test` 增加 Variables `PACKAGES_URL`、`CF_ZONE_ID` 和 Secret `CF_PURGE_TOKEN`（仅安装包域名所在 Zone 的缓存清理权限）。普通首发不需要。GitHub 自带的 `GITHUB_*`、`github.token`、工作流输入不需手填为 Secrets。

## 5. 第一次手动发布

仓库初始可以没有 `registry/`。先选自己拥有且允许公开分发的 DFL ZIP。下面是**本地演练模板，不要原样合并**。示例要求 `plugin.json` 的 `id=demo`、`version=1.2.0`、`api=2`。按实际包替换身份、作者、数字 ID、授权摘要、大小与哈希。只有确实不限定游戏版本时才用 `gameVersions: []`。

```powershell
$zip = (Resolve-Path .\demo.zip).Path
uv run --locked python -m tools.registry inspect $zip
$hash = (Get-FileHash $zip -Algorithm SHA256).Hash.ToLowerInvariant()
$hash; (Get-Item $zip).Length
(Get-FileHash 'D:\授权存档\demo.txt' -Algorithm SHA256).Hash.ToLowerInvariant()
```

**PR 1**：只加 `registry/sources/local/example.demo.json`，合并前确认作者身份。门户已创建来源 PR 时直接使用其文件，以下 `permissionRef` 必须跟随该文件。

```json
{"schemaVersion":1,"modId":"example.demo","loader":"dfl","pluginId":"demo","name":"Demo","author":"Example","ownerGithubIds":[123456],"source":{"type":"local"},"sync":{"mode":"author-push","channel":"stable","autoPublish":false},"permissionRef":"demo-permission"}
```

**PR 2**：由 `RELEASE_MAINTAINER_IDS` 内的账号在同仓库分支提交以下两份记录，不混入来源或脚本修改。授权文件原件留在私有存档。`registry/permissions/demo-permission.json`：

```json
{"modId":"example.demo","redistribution":true,"evidenceSha256":"<授权原件的64位小写SHA256>"}
```

`registry/releases/example.demo/r1.json`：

```json
{"schemaVersion":1,"modId":"example.demo","loader":"dfl","pluginId":"demo","releaseId":"r1","sequence":1,"version":"v1.2.0","channel":"stable","dflApi":2,"gameVersions":[],"dependencies":[],"conflicts":[],"artifacts":[{"id":"main","kind":"main","filename":"demo.zip","size":1234,"sha256":"<ZIP的64位小写SHA256>","origin":{"provider":"local","fileId":"demo-upload"},"install":{"handler":"dfl-zip"}}]}
```

1. `uv run --locked python -m tools.registry validate registry` 无报错后提交。两个 PR 都应通过 `validate`。历史版本只追加，不能改写。手工上传原包到私有暂存桶 `incoming/<实际小写sha256>.zip`，不要重压缩。门户已冻结相同摘要则不需再次上传。
2. A 在 [Actions](https://github.com/AsterleedsGuild0/DefiladeModRegistry/actions) → **Freeze and scan registry** → Run workflow → `main`、`test`、首次 `force_rescan=false`。确认 Docker 样本检查通过，记录 `Report SHA256` 和待处置的警告编号。BLOCK/ERROR 不发布。
3. B 核实授权及扫描证据，保持 main 提交不变，运行 **Publish signed registry to R2**，环境 `test`，`report_sha256` 用上一步报告摘要而非 ZIP 哈希；无警告 `resolutions={}`，有警告逐项填写真实处置。空桶 `revision=1`，以后大于所有已使用修订号（包括失败残留与续签）。完成环境审批。
4. 用浏览器或 PowerShell 匿名验证。下列检查仅验证可达性和文件内容，签名由下一节管理器验证。

```powershell
$registry = 'https://你的目录域名'
$packages = 'https://你的安装包域名'
$r = (Invoke-RestMethod "$registry/metadata/timestamp.json").signed.version
Invoke-RestMethod "$registry/revisions/$r/snapshots/$r/catalog.json" | Select-Object revision,mods
$out = Join-Path $env:TEMP "defilade-$hash.zip"
Invoke-WebRequest "$packages/blobs/sha256/$($hash.Substring(0,2))/$hash.zip" -OutFile $out
if ((Get-FileHash $out).Hash.ToLowerInvariant() -ne $hash) { throw 'ZIP digest mismatch' }
```

## 6. 管理器验收

[DefiladeBundle → Environments → test](https://github.com/AsterleedsGuild0/DefiladeBundle/settings/environments) 只设三个 Variables：`REGISTRY_URL`、`PACKAGES_URL`（HTTPS 基址，不含对象路径或查询串）、`TUF_ROOT_B64`（与 Registry 测试根完全一致）。不要填写任何云端私钥。它们在**构建时**注入，修改后旧客户端不变。

在 [Manager 工作流](https://github.com/AsterleedsGuild0/DefiladeBundle/actions/workflows/release.yml) 选择普通分支运行，下载 `Windows-amd64`，不是 `Windows-UI`。用独立游戏副本验证目录、安装、重启后识别、停用和卸载。再追加不同版本 `r2`、`sequence=2`，重走扫描及发布，确认可更新。测试和生产不要共用缓存或安装目录。

## 7. 可选：部署投稿门户

在 `apps/portal` 操作。**顶层是测试环境，不传 `--env test`**。生产才用 `--env production`。D1 已存在时不要重复创建。

```powershell
npx wrangler login
npx wrangler d1 create defilade-portal-test
npx wrangler r2 bucket create defilade-intake-test
# 先将返回的 database_id 写入 wrangler.jsonc 顶层 d1_databases[0]
npx wrangler d1 migrations apply DB --remote
```

- `apps/portal/wrangler.jsonc`：保持绑定 `DB`、`INTAKE`、`WORKER_SELF_REFERENCE`，核对 `PORTAL_ENV=test`、`PORTAL_BUCKET` 与 `r2_buckets[0].bucket_name` 一致。远端应已应用 `migrations/` 中包括 `0002_recovery.sql` 在内的迁移。非敏感变量填对应 `vars`；本地开发使用不提交的 `.env.local`。不要用 `NEXT_PUBLIC_`。公开仓库不便公开的值也可以作为 Worker Secret。
- 创建一个 GitHub OAuth App，回调 `https://门户域名/api/auth/callback/github`。另建两个 GitHub App，仅安装到 `AsterleedsGuild0/DefiladeModRegistry`。投稿 App 需要 Contents、Pull requests 读写；任务 App 另需 Actions 写。App ID、安装 ID、bot 用户 ID 是三种不同值。不要给任一 App 合并豁免。

| Worker Variables | Worker Secrets（逐个用 `npx wrangler secret put 名称`） |
|---|---|
| `AUTH_URL`（门户 HTTPS origin）、`AUTH_GITHUB_ID`、`PORTAL_ADMIN_IDS`（数字 ID 逗号分隔） | `AUTH_SECRET`（独立随机值，至少 32 随机字节）、`AUTH_GITHUB_SECRET` |
| `SUBMISSION_APP_ID`、`SUBMISSION_INSTALLATION_ID`、`TASK_APP_ID`、`TASK_INSTALLATION_ID` | `SUBMISSION_APP_KEY_B64`、`TASK_APP_KEY_B64`（各自 PEM 整体 Base64） |
| `PORTAL_ENV`、`PORTAL_BUCKET`、`R2_ACCOUNT_ID`、`REGISTRY_URL`、`SCAN_PUBLIC_B64`（门户扫描公钥） | `PORTAL_R2_ACCESS_KEY_ID`、`PORTAL_R2_SECRET_ACCESS_KEY`（仅入口桶） |
| 可选 `NEXUS_GAME_DOMAINS`（逗号分隔） | 可选 `NEXUS_API_KEY`，未获授权时不配置 |

入口桶 CORS 仅允许门户 origin 的 `PUT` 和 `Content-Type`。`uploads/`、`started/` 至少保留 5 天，`results/` 至少保留至投稿完成。确保已配置 `intake-test` 和仓库 `PORTAL_TASK_BOT_ID`。`npm run build:worker` 后 `npm run deploy`，核对实际域名与 OAuth、`AUTH_URL`、CORS 完全一致。

验收：A 登录 `/submit` 上传授权 ZIP → Actions 自动出现 **Inspect portal candidate**（手动触发会被 bot 身份条件跳过）→ 确认版本和摘要 → 提交来源 PR。B 登录 `/admin/reviews` 独立初审；A 不能自审。重复提交不应生成第二个 PR。初审不自动合并或发布，仍按第 5 节维护者流程操作。GitHub 来源测试用最新稳定 Release 唯一 ZIP 或登记 `sync.assetPattern`；Nexus 未配置 API 时只测试手填文件 ID 加自备 ZIP。

## 8. 回归与运维开关

| 操作 | 验收条件 |
|---|---|
| 同一天重跑扫描，再开启 `force_rescan` | 签名、规则、版本、病毒库均相同且原扫描未超过 24 小时才出现 `Reused scan`；强制模式重新检查不同 ZIP。已发布且未变的候选显示 `Inherited approval` |
| 手动运行 **Renew published registry metadata**，选 test | 确认执行步骤未被跳过。剩余超过 3 天保持原 revision；临近到期产生更高修订且不混入未发布变更。不要手改线上签名时间 |
| 手动运行 **Audit R2 storage and collect orphaned packages**，选 test，`apply=false` | 列出容量与受保护对象，不删除。不要为测试打开删除。环境 `R2_CLEANUP_APPLY` 与手动 `apply` 均开启才执行写入 |
| 手动运行 **Discover GitHub candidates** | 只对 `automatic` / `assisted` 的 GitHub 来源发现新附件并开 Issue；无符合来源时不产生 Issue，不自动发布 |

`R2_RENEW_SCHEDULE` 和 `R2_CLEANUP_SCHEDULE` 是仓库级开关，定时任务会遍历 test 和 production。两个环境都准备好并核实隔离后才打开。续签环境另需 `R2_RENEW_ENABLED=true`。生产部署需新建 `production`、`scan-production`、`intake-production`、`renew-production`、`cleanup-production`，新的数据库、桶、OAuth 回调与全部密钥；管理器用 `production` 环境和 tag 构建。通过[撤销和恢复演练](04-security-review.md#撤销与恢复)前不要设置 `M3_RELEASE_APPROVED=true`。

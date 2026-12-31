# Defilade Mod Registry

[Defilade MOD Manager](https://github.com/AsterleedsGuild0/DefiladeBundle) 的社区模组目录与签名分发工具。玩家请从[管理器发行页](https://github.com/AsterleedsGuild0/DefiladeBundle/releases)下载客户端，不需要克隆本仓库或配置云服务。

**当前处于内部测试阶段，尚未开放公开投稿。** 本仓库管理注册记录和发布历史，不在 Git 中保存安装包、授权原件或私钥。请勿在 Issue 或 PR 中粘贴访问凭据、临时下载链接或未授权文件。

## 模组作者

- DFL 包保留 `dfl/plugins/<pluginId>/plugin.json` 和 `main.gd`，API 为 2。DefiladeSE 包使用原生 `mod.json`，声明入口或资源。
- 每个发布只包含一个插件、一个主 ZIP。压缩包上限 64 MiB，解压总量 256 MiB，文件树最多 4096 个节点。详见[安装包规范](docs/mod-registry-docs/07-package-spec.md)。
- `registry.json` 是可选的投稿描述，不替代游戏清单。`pluginId` 对应游戏内身份，`modId` 由中央仓库分配。GitHub 公开可见不等于允许转载，发布前必须核实授权。

首次部署请从[测试环境配置与验收手册](docs/mod-registry-docs/09-test-deployment.md)开始。先验证签名发布和管理器安装，再接入投稿门户。手册按环境区分 GitHub Variables、Secrets 和 Cloudflare 绑定。

## 本地检查

安装 [uv](https://docs.astral.sh/uv/) 后在仓库根目录运行。Python 版本和依赖由 `pyproject.toml` 与 `uv.lock` 管理。

```sh
uv sync --locked --group scan
uv run --locked --group scan python -m unittest discover -s tests -v
```

检查自己的安装包和投稿清单（替换示例路径）：

```sh
uv run --locked python -m tools.registry inspect /path/to/example.zip
uv run --locked python -m tools.registry author /path/to/registry.json
```

设置 `GO_INTEROP=1` 可用 Go 验证 Python 生成的 TUF 信任链。将 `MANAGER_REPO` 指向管理器仓库绝对路径，可通过本地 S3 测试服务验证 DFL/SE 安装、更新、撤销与卸载。两项均需 Go；`GO` 可指定可执行文件路径。

## 投稿门户

`apps/portal` 使用 Cloudflare Workers、D1 与 R2，提供目录检索、GitHub 登录、仓库和本地 ZIP 投稿、审核与任务查询。使用 Node 24，在该目录依次执行 `npm ci`、`npm run db:local` 和 `npm run dev`。未配置登录时仅可浏览。部署前请阅读 [M4 环境与权限配置](docs/mod-registry-docs/03-portal-api.md#6-m4-测试部署)，不要将正式签名凭据交给门户。

GitHub 定时检查只生成候选 Issue。Nexus 投稿需提供原始 ZIP，未授权时仅解析主页地址，不访问 Nexus API。详见 [M5 来源发现](docs/mod-registry-docs/03-portal-api.md#7-m5-来源发现)。

## 维护与发布

R2 容量巡检和 ZIP 回收默认只读。先核对引用清单与备份，再按 [M6 存储巡检与回收](docs/mod-registry-docs/05-implementation-plan.md#m6-存储巡检与回收) 分环境开启定时执行。

首次发布后启用[已发布快照续签](docs/mod-registry-docs/02-registry-spec.md#已发布快照续签)。门户升级时先应用 D1 迁移，并同步更新入口桶生命周期与扫描工作流。

1. 参考[注册协议与 CLI](docs/mod-registry-docs/02-registry-spec.md)准备 `registry/` 记录。普通投稿只修改来源；`RELEASE_MAINTAINER_IDS` 中的维护者通过独立 PR 提交授权和新增版本。用 `tools.registry validate` 校验记录。PR 通过不等于发布批准。
2. 本地使用 `tools.registry init` 建立独立测试信任根，`publish` 生成带签名的站点，`verify` 使用站外根验证。测试密钥不得用于生产。根私钥离线保管。
3. R2 使用私有暂存桶、公开安装包桶和目录桶。ZIP 按 SHA256 寻址，先写不可变快照，最后切换 `metadata/timestamp.json`。测试和生产分别使用 GitHub Environments 的密钥与变量，详见[环境配置](docs/mod-registry-docs/02-registry-spec.md#7-m2-测试分发)。

R2 发布必须先运行 `Freeze and scan registry`，再由另一位维护者核对同一提交的报告摘要与警告，手动运行发布工作流。管理器只需要公开分发地址和可信根。TUF 验证来源、有效期及内容一致性，不代替代码审核。参见[审核、撤销及根轮换操作手册](docs/mod-registry-docs/04-security-review.md#8-m3-操作手册)。

## 设计与兼容性

[总体架构](docs/mod-registry-docs/01-architecture.md) · [JSON Schema](packages/schemas/registry.json) · [门户设计](docs/mod-registry-docs/03-portal-api.md) · [实施计划](docs/mod-registry-docs/05-implementation-plan.md) · [管理器接入](docs/mod-registry-docs/06-manager-integration.md) · [旧源兼容](docs/mod-registry-docs/08-compatibility.md)

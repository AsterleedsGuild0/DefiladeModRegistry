# Registry 协议规范

v1.1 设计稿。文档版本与线上 `schemaVersion: 1` 分开管理。以下为协议约束，不是已实现的 Schema。

## 1. 身份与编码

分发数据为 UTF-8 JSON；时间 UTC RFC3339，大小为字节整数，SHA256 为 64 位小写十六进制。URL 仅 HTTPS。拒绝重复键、未知主版本和不支持的必要约束；忽略未知可选字段。

- `registryId`：管理器预置的分发仓库身份，不随 CDN 域名变化。
- `modId`：仓库内永久 ID，3～128 个小写 ASCII 字母、数字、点或连字符，以字母或数字开头和结尾，不随作者或上游变化。
- `loader` 与 `pluginId`：原生安装身份，按 [07](07-package-spec.md) 校验。组合在仓库内唯一，禁止占用内置官方 ID 或形成 Windows 路径冲突。首次发布后不得原地改绑。

## 2. 注册记录与作者投稿

中央维护记录示例（Git 中的 YAML，生成前按 Schema 校验）：

```yaml
schemaVersion: 1
modId: community.example
pluginId: example_mod
loader: dfl
name: Example
author: ExampleAuthor
ownerGithubIds: [123456]
source:
  type: github
  url: https://github.com/example/mod
  repositoryId: 12345678
  manifestPath: registry.json
sync:
  mode: automatic
  channel: stable
  assetPattern: 'example-*.zip'
  autoPublish: false
permissionRef: perm-example
```

`source.type` 为 github/nexus/local。GitHub 绑定不可变 repositoryId；Nexus 记录 gameDomain、modId 和候选 fileId；本地候选关联 uploadId。`sync.mode` 为 automatic/assisted/author-push/disabled，仅控制发现和获取。首版只发布 stable，必须人工审批。维护者核验作者数字 ID、许可及再分发权；GitHub 不等于开源。

作者可在源码仓库根目录提供 `registry.json`：

```json
{
  "schemaVersion": 1,
  "pluginId": "example_mod",
  "loader": "dfl",
  "name": "Example",
  "author": "ExampleAuthor",
  "license": "MIT",
  "description": "示例模组",
  "release": {"assetPattern": "example-*.zip"}
}
```

可由维护者外置补齐，不要求打入 ZIP。不能替代 `plugin.json` 或 `mod.json`，不能覆盖中央身份、授权、信任或分发地址。

## 3. Release

```json
{
  "schemaVersion": 1,
  "modId": "community.example",
  "pluginId": "example_mod",
  "loader": "dfl",
  "dflApi": 2,
  "releaseId": "r-000002",
  "sequence": 2,
  "version": "v1.2.0",
  "channel": "stable",
  "gameVersions": [],
  "dependencies": [],
  "conflicts": [],
  "artifacts": [{
    "id": "main", "kind": "main", "filename": "example.zip",
    "size": 123456, "sha256": "<sha256>",
    "origin": {"provider": "github", "fileId": "123"},
    "install": {"handler": "dfl-zip"}
  }]
}
```

哈希、签名和域名仅示意。每个 modId 内 releaseId 唯一，sequence 为严格递增的正整数，正式记录合并时串行分配，重试复用。version 为规范化原生版本；同版本换包重新审核并分配新 releaseId、sequence，相同版本相同哈希重复提交不发布。禁止仅凭 sequence 自动降级。

仅接受一个 `main` ZIP；拒绝 optional、patch、安装脚本和路径映射。handler 仅 `dfl-zip` 或 `se-zip`，必须匹配 loader。DFL 要求 dflApi=2，SE 可声明 minSE。gameVersions 为空表示未声明限制，不保证兼容；非空按游戏标识匹配。依赖和冲突按 modId 及可选闭区间 minSequence/maxSequence 检查，不自动求解；约束无法验证时阻止自动安装。

## 4. 快照与目录

签名入口必须绑定 registryId、单调 revision、expiresAt 以及 catalog 的 path、sha256、size。逻辑载荷如下，实际签名封装由 M0 冻结：

```json
{
  "schemaVersion": 1,
  "registryId": "official-community",
  "revision": 129,
  "expiresAt": "2027-01-07T00:00:00Z",
  "catalog": {"path": "snapshots/129/catalog.json", "sha256": "<sha256>", "size": 12345}
}
```

catalog 含 schemaVersion、registryId、revision、mods、revocations。单个 mods 项示例：

```json
{
  "modId": "community.example", "pluginId": "example_mod", "loader": "dfl",
  "name": "Example", "author": "ExampleAuthor", "description": "示例模组",
  "sourceType": "github", "sourceUrl": "https://github.com/example/mod",
  "distribution": "registry",
  "latest": {
    "releaseId": "r-000002", "sequence": 2, "version": "v1.2.0", "channel": "stable",
    "dflApi": 2, "gameVersions": [], "dependencies": [], "conflicts": [],
    "artifactId": "main", "handler": "dfl-zip", "size": 123456, "sha256": "<sha256>"
  },
  "manifest": {"path": "mods/community.example.json", "sha256": "<sha256>", "size": 3456}
}
```

latest 是推荐 Release 与主附件的投影，生成时校验一致，包含全部安装约束。无可用版本时为 null。manifest 在同一快照根下，含身份与完整发布列表，历史条目须标明是否仍可下载。路径禁止绝对地址、越界及跨快照引用。摘要和大小针对 HTTP 传输解码后的实际字节。客户端只从预置分发域名拼接 `/blobs/sha256/<哈希前两位>/<完整哈希>.zip`，sourceUrl 仅展示，本地投稿可省略。

revocations 每项带 reason：`scope=release` 附 modId、releaseId，仅下架对应发布；`scope=hash` 附 sha256，确认恶意后跨渠道阻止该文件。撤销优先于推荐、回滚及缓存。

## 5. 信任与恢复

M0 选用标准 TUF Metadata 信封（Ed25519），不叠加自定义签名，不允许降级。M1 本地测试站按 revision 分目录，目录内 `metadata/` 提供根、timestamp、snapshot、targets，`targets/index.json` 为受保护入口。独立站点使用 `consistent_snapshot=false`，不能直接覆盖同一生产地址。根信任必须从站外预置，不从待验证站点引入。

## 6. 本地 CLI（仅测试）

在仓库根执行 `uv run --locked python -m tools.registry`，后接下列子命令。测试目录 `WORK` 放在仓库之外，限制为当前用户可读写。

- `init WORK/keys`：生成四个角色的测试密钥与公开 root.json，不覆盖已有目录。移走 root.pem 后仍可发布。禁止将测试密钥用于生产或提交 Git。
- `inspect example.zip`、`author registry.json`：分别检查原生包及作者清单。
- `validate registry`：检查 `sources/<type>/<modId>.yaml`、`permissions/<permissionRef>.json`、`releases/<modId>/<releaseId>.json`、`revocations/<记录名>.json`。均可用 JSON 或 YAML。授权记录包含 modId、redistribution=true、evidenceSha256，仅作测试声明，不代表审核通过。
- `publish WORK/keys registry WORK/packages WORK/output`：提供以完整小写 SHA256 命名的 `.zip`。每次调用创建新 revision，保留数字目录以保持递增。仅发布完整验证通过的独立测试站；同目录并发写被拒绝。进程异常退出确认无发布任务后方可清理 `.publishing` 锁。
- `verify WORK/keys/root.json WORK/output/1 --minimum 1`：从外部根验证站点，最低 revision 由调用者提供。生产信任状态、轮换、审批和撤销对账不在本地 CLI 中。
- `uv run --locked python -m unittest discover -s tests` 运行样本测试；设置 `GO_INTEROP=1` 并提供 Go 工具链后同时运行 Go 互操作验证。

必须交付离线根授权、轮换与撤销、过期续签、断代恢复流程及跨语言正反测试向量。续签分配新 revision。客户端核验及安装状态见 [06](06-manager-integration.md)。

# 社区安装包规范

v1.1 设计稿。面向 Registry 在线包；不取消原有本地目录、加载器导入及旧包兼容能力。以 `packages.go`、`framework.go`、`transaction.go` 为客户端适配依据。社区审核可更严格，不能发布客户端无法安装的包。

## 通用边界

| 项目 | 上限（含） |
|---|---:|
| ZIP 文件 | 64 MiB |
| 单个解压文件 | 64 MiB |
| 解压总量 | 256 MiB |
| ZIP 条目及遍历文件树节点（分别计，根除外） | 4096 |
| 社区新增压缩比限制（单文件及总量） | 100:1 |

1 MiB = 1,048,576 字节。以实际读取量限流，不能只信 ZIP 头；压缩长度为零而内容非空时拒绝。服务端和社区客户端均执行。拒绝加密、链接、特殊文件、重复路径、大小写冲突、绝对路径、盘符、UNC、反斜杠、空路径段、`.`、`..`、ADS、Windows 保留名、含 `~` 或以点/空格结尾的路径段。按 [04](04-security-review.md) 处理嵌套归档和高风险内容。

每次发布一个 ZIP、一个原生插件。不得夹带第二个插件、加载器本体、安装程序或任意路径映射。`registry.json` 仅供投稿，不作为原生清单。版本按 `packages.go` 规范化为 `v主.次.补丁`，必须通过 `validTag` 并与发布版本一致；首版社区 stable 不接受预发布。必须同时匹配 loader 和 pluginId。

## DFL：dfl-zip

- ID 匹配 `^[a-z0-9_-]{1,80}$`，满足本地安全路径要求，排除 `dfl`。ZIP 必须保留 `dfl/plugins/<pluginId>/` 布局，不接受额外外层目录。
- 该目录包含 `plugin.json` 和非空 `main.gd`。原生清单示例：

```json
{"id":"example_mod","name":"Example","version":"1.2.0","api":2}
```

- 原生 `api` 和目录 `dflApi` 均为 2，不声明 minSE。官方插件的 `dfl/dynamic_teams.json`、`BattleReports.html` 等特例仍由现有白名单管理，不为社区包开放任意附带文件写入。

## DefiladeSE：se-zip

- ID 匹配 `^[a-zA-Z0-9_-][a-zA-Z0-9_.-]{0,79}$`，满足安全路径要求，大小写不敏感排除 `DefiladeSE`、`dumps`。包内 ID 不加 `se:`。
- 推荐 `mods/<pluginId>/mod.json`；解析以清单所在目录为基准，安装固定到 `mods/<pluginId>/`。示例：

```json
{"id":"example_se","name":"Example SE","version":"1.2.0","entry":"main.gd","depends":[]}
```

- 社区投稿要求显式 ID 和版本，不依赖本地旧包解析的目录名和默认版本。未指定 entry 时按现有规则选择 `main.gd` 或已声明资源。entry、packs、patches 至少有一个有效引用，所有引用必须为目录内非空文件且不触及保护路径。不得覆盖存档、设置等受保护文件。
- 可声明带 v 的 minSE，不声明 dflApi。保留原生 depends 校验，Registry 依赖不能取消游戏依赖。加载器未安装、版本不足、依赖缺失或循环时不得自动安装。

## 共用验收样本

Go 安装端与 Python 审核端共用相同 ZIP、预期原生身份、文件清单及拒绝原因。覆盖两种合法包、每项上限及超限、ID/版本不符、DFL 多一层目录、SE 纯资源包与缺失引用、大小写重名、双清单、保护路径及加载器混入。新增社区限制不应误用于旧版本地导入。

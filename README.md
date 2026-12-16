# guoapp 模块索引

应用内模块商店读取本仓库的 `index.json`。

## 工作方式

- `modules.json` 是模块注册表，列出已上架的模块仓库和集中分类映射，由维护者手动修改。
- 定时任务每 6 小时（也可在 Actions 里手动运行）查一遍这些仓库的最新 Release，取出该标签下的 `manifest.json` 和 `main.js`，校验后把版本、标签、两个文件的 sha256、`category` 和 `kind` 写进 `index.json`。
- 生成前会校验整份输出索引；分类缺失、分类非法、分类冲突或 `kind` 非法都会让任务失败，不会写回 `index.json`。
- 同一标签已存在时，任务只读取该标签的 `manifest.json` 来补全或刷新 `category`、`kind`，保留原标签和 sha256；`manifest.json` 与已记录的 sha256 不一致时给出警告并保留原条目。
- 同一模块可同时保留多个 `api` 槽位的条目：任务只更新最新 Release 对应的槽位，低 `api` 的旧条目保留给旧版应用。
- 上架的模块都在 guoapp-modules 组织内，代码改动经维护者合并、由维护者打标签发版，新版本直接更新进索引。
- 应用按索引里的标签从 GitHub 或 jsDelivr 下载这两个文件，sha256 不符就拒绝安装，所以发版后再改动标签或文件不会生效。

## 模块清单

`modules.json` 使用对象格式：

```json
{
  "repos": [
    "guoapp-modules/duanju-one",
    "guoapp-modules/hanime1"
  ],
  "categories": {
    "duanju-one": "drama",
    "hanime1": "anime"
  }
}
```

- `repos`：模块仓库列表，每项为 `owner/repo`。
- `categories`：集中分类映射，可省略；键为模块 `manifest.json` 里的 `id`，值为合法分类。
- 兼容旧格式：顶层直接写仓库数组（如 `["guoapp-modules/duanju-one"]`）仍然接受，等价于 `repos` 为该项、`categories` 为空。此时模块必须在自己的 `manifest.json` 里声明 `category`。
- 新模块应在 `manifest.json` 中声明 `category`；已上架模块可以继续通过 `categories` 配置，也可以两者同时存在。
- 每个模块的 `manifest.json` 分类与 `categories` 映射至少存在一个；两者同时存在时必须相同，否则生成失败。分类缺失、不是字符串或不在允许值内同样会让生成失败（退出码非 0，打印 `::error::`，不改写 `index.json`）。

分类允许值：

| 值 | 含义 |
| --- | --- |
| `drama` | 短剧 |
| `video` | 影视 / 综合视频 |
| `anime` | 动漫 |
| `comic` | 漫画 |
| `gallery` | 图集 / 写真 |
| `novel` | 小说 |
| `live` | 直播 |
| `audio` | 音频 |
| `service` | 服务 / 工具 |
| `other` | 其他 |

## 内容类型

索引条目的 `kind` 只由生成器从 `manifest.json` 的 `comic`、`novel` 布尔值和 `capabilities` 推导，不读取模块手写的 `kind` 字段（写了也会被忽略）。允许值为 `video`、`comic`、`novel`、`mixed`，按以下顺序判定：

1. `comic` 与 `novel` 均为 `true`，或 `capabilities` 同时包含 `comic` 与 `novel` → `mixed`
2. 仅 `comic` 为 `true` → `comic`
3. 仅 `novel` 为 `true` → `novel`
4. 其余 → `video`

只有布尔值 `true` 算作声明，`capabilities` 只读取数组。生成器会校验每条输出条目的 `kind`，非法值同样导致生成失败。

## 索引字段

`format` 保持 `1`。条目在原有字段（`id`、`name`、`version`、`description`、`api`、`adult`、`repo`、`tag`、`sha256`）基础上新增：

```json
{
  "id": "beabox",
  "name": "笔盒",
  "version": "1.0.1",
  "description": "分类视频 · 在线搜索",
  "api": 1,
  "adult": true,
  "repo": "guoapp-modules/beabox",
  "tag": "v1.0.1",
  "sha256": {
    "manifest.json": "…",
    "main.js": "…"
  },
  "category": "video",
  "kind": "video"
}
```

`category` 与 `kind` 是可选的新增字段，旧版应用会忽略它们；生成器现在总是要求每条输出都带有合法的 `category` 和 `kind`。旧的 `format: 1` 索引条目若缺少这两个字段，会在下次生成时按 `manifest.json` 或 `categories` 映射补齐。

## 上架

1. 在自己的账号下用 [template](https://github.com/guoapp-modules/template) 写好模块，发布 Release；新模块在 `manifest.json` 中声明合法 `category`。
2. 在本仓库开 issue 申请上架，附上模块仓库地址。
3. 维护者按下面的要求审核。通过后会邀请你加入 guoapp-modules 组织，接受邀请后，在模块仓库的 Settings › General › Transfer ownership 里把仓库转到 guoapp-modules。
4. 维护者把仓库加入 `modules.json` 的 `repos`，下次更新索引时上架。若模块未在 `manifest.json` 中声明分类，则同时在 `categories` 中配置；两者都写时必须一致。

要求：

- 仓库公开，仓库名与模块标识相同，用 template 的 CI 发版。
- 新模块在 `manifest.json` 中声明合法的 `category`；旧模块可通过 `modules.json` 的 `categories` 映射分类，但两者同时存在时必须一致。
- 以 GPL-3.0 许可发布，根目录保留 template 自带的 `LICENSE`。
- 代码可读，不压缩、不混淆。
- 只请求清单 `hosts` 里的域名，用途与站源功能相符。
- 不收集或上传与站源功能无关的用户数据，不下载执行远程代码。
- 标识和别名不与已上架的模块重复。

转入后你仍是仓库的协作者，提交记录照旧保留，可以管理 issue 和 PR。之后的代码改动从你的 fork 提 PR，由维护者合并并发版。

## 本地校验

离线运行生成器测试：

```sh
python -m unittest discover -s tests
```

运行索引生成器需要 `.module-ci/scripts/check_module.py`（从 `guoapp-modules/.github` 检出）和网络：

```sh
python scripts/update_index.py --checker .module-ci/scripts --trusted guoapp-modules --scope trusted
```

GitHub 接口受限时可加 `--reuse-tags`，沿用 `index.json` 中已有的标签，只读取对应标签的 `manifest.json` 来刷新分类和内容类型。

## 请求新站源

想要还没有的站源，可以在本仓库用「请求新站源」模板开 issue。站源由社区自愿编写，请求不保证会有人接手。

## 撤下

违反上述要求、站点长期失效或站点权利人要求时，从 `modules.json` 的 `repos` 删除该仓库（`categories` 中的对应项可一并清理），下次更新时从索引移除。已安装的用户不受影响，只是不再收到更新。

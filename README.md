# guoapp 模块索引

应用内模块商店读取本仓库的 `index.json`。

## 工作方式

- `modules.json` 是模块注册表，列出已上架的模块仓库和集中分类映射，由维护者手动修改。
- 定时任务每 6 小时（也可在 Actions 里手动运行）查一遍这些仓库的最新 Release，取出该标签下的 `manifest.json` 和 `main.js`，校验后把版本、标签、两个文件的 sha256、`category` 和 `kind` 写进 `index.json`。
- 生成前会校验整份输出索引；分类缺失、分类非法、分类冲突、`kind` 非法或 `requirements` 非法都会让任务失败，不会写回 `index.json`。
- 同一标签已存在时，任务只读取该标签的 `manifest.json` 来补全或刷新 `category`、`kind` 和 `requirements`，保留原标签和 sha256；`manifest.json` 与已记录的 sha256 不一致时给出警告并保留原条目。
- 同一模块可同时保留多个 `api` 槽位的条目：任务只更新最新 Release 对应的槽位，低 `api` 的旧条目保留给旧版应用。
- 模块仓库以 `modules.json` 的 `repos` 为准，不限制仓库所有者。
- 应用按索引里的标签从 GitHub 或 jsDelivr 下载这两个文件，sha256 不符就拒绝安装，所以发版后再改动标签或文件不会生效。

## 模块清单

`modules.json` 使用对象格式：

```json
{
  "repos": [
    "zhao-zg/guoapp-modules",
    "zhao-zg/zhibo"
  ],
  "categories": {
    "17rip": "video",
    "zhibo": "live"
  }
}
```

- `repos`：模块仓库列表，每项为 `owner/repo`。
- `categories`：集中分类映射，可省略；键为模块 `manifest.json` 里的 `id`，值为合法分类。
- 兼容旧格式：顶层直接写仓库数组仍然接受，等价于 `repos` 为该项、`categories` 为空。此时模块必须在自己的 `manifest.json` 里声明 `category`。
- 每个模块的 `manifest.json` 分类与 `categories` 映射至少存在一个；两者同时存在时必须相同，否则生成失败。分类缺失、不是字符串或不在允许值内同样会让生成失败。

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

索引条目的 `kind` 只由生成器从 `manifest.json` 的 `comic`、`novel` 布尔值和 `capabilities` 推导，不读取模块手写的 `kind` 字段。只有值为 `true` 的布尔值和 `capabilities` 数组中的项会被读取。允许值为 `video`、`comic`、`novel`、`mixed`，按以下顺序判定：

1. `comic` 与 `novel` 均为 `true`，或 `capabilities` 同时包含 `comic` 与 `novel` → `mixed`
2. 仅 `comic` 为 `true` → `comic`
3. 仅 `novel` 为 `true` → `novel`
4. 其余 → `video`

## 索引字段

`format` 保持 `1`。条目在原有字段基础上新增 `category` 和 `kind`，例如：

```json
{
  "id": "101movies",
  "name": "101Movies",
  "version": "1.0.0",
  "description": "101Movies 影视与剧集点播源（多线路优选、实测探活与内嵌广告切片剔除）",
  "api": 1,
  "adult": false,
  "repo": "zhao-zg/guoapp-modules",
  "tag": "v1.0.14",
  "path": "101movies",
  "sha256": {
    "manifest.json": "…",
    "main.js": "…"
  },
  "category": "video",
  "kind": "video"
}
```

旧版应用会忽略这些新增字段。

`requirements` 也是可选追加字段，由生成器从 `manifest.json` 推导，不能手写；旧版应用会忽略。允许值：

| 值 | 推导条件 | 应用内标注 |
| --- | --- | --- |
| `login` | 清单声明了非空的 `auth.url` | 需登录 |
| `settings` | 清单声明了非空 `settings`（设置项数组，或“键 → 默认值”对象） | 需配置 |

数组为空或字段缺失表示没有已知依赖；`update_index.py` 会校验其中只含允许值且不重复。应用在在线仓库与首次启动的站源选择列表里据此提示用户，避免把需要登录或配置才能用的站源当成开箱即用。

## 上架

1. 在自己的账号下用 [template](https://github.com/zhao-zg/template) 写好模块，发布 Release，并在 `manifest.json` 中声明合法的 `category`。
2. 在本仓库开 issue 申请上架，附上模块仓库地址。
3. 维护者按下面的要求审核，通过后把仓库加入 `modules.json` 的 `repos`；若模块未在 `manifest.json` 中声明分类，则同时在 `categories` 中配置。下次更新索引时上架。

要求：

- 仓库公开，用 template 的 CI 发版；单模块仓库名与模块标识相同，多模块项目的子目录名与模块标识相同。
- Release 标签下要直接包含 `manifest.json` 和 `main.js`（单模块放根目录，多模块放第一层子目录），只把模块打包成 zip 发布时索引无法收录。
- 新模块在 `manifest.json` 中声明合法的 `category`；旧模块可通过 `modules.json` 的 `categories` 映射分类，两者同时存在时必须一致。
- 以 GPL-3.0 许可发布，根目录保留 template 自带的 `LICENSE`。
- 代码可读，不压缩、不混淆。
- 只请求清单 `hosts` 里的域名，用途与站源功能相符。
- 不收集或上传与站源功能无关的用户数据，不下载执行远程代码。
- 标识和别名不与已上架的模块重复。

## 多模块项目

一个仓库也可以发布多个站源，按根目录下的子目录组织，每个子目录各带 `manifest.json` 和 `main.js`：

```
foo/manifest.json
foo/main.js
bar/manifest.json
bar/main.js
```

索引里的每个模块各自一条，用 `path` 指向子目录，标签是整个项目的发版标签，条目的版本取各自清单里的版本：

```json
{ "id": "foo", "repo": "zhao-zg/pack", "tag": "v2.0.0", "path": "foo", "version": "1.2.0" }
```

`update_index.py` 会自动识别：根目录有 `manifest.json` 的按单模块处理，否则扫描第一层子目录。多模块项目的索引条目需要应用 2.0.7+147 起才能安装，旧版应用会因下载路径不符拒绝安装该条目，但不影响其他模块。

## 本地校验

离线运行生成器测试：

```sh
python -m unittest discover -s tests
```

运行索引生成器需要本仓库的 `scripts/check_module.py` 和网络：

```sh
python scripts/update_index.py --checker scripts --trusted zhao-zg --scope trusted
```

GitHub 接口受限时可加 `--reuse-tags`，沿用 `index.json` 中已有的标签，只读取对应标签的 `manifest.json` 来刷新分类、内容类型与依赖条件。

## 请求新站源

想要还没有的站源，可以在本仓库用「请求新站源」模板开 issue。站源由社区自愿编写，请求不保证会有人接手。

## 撤下

违反上述要求、站点长期失效或站点权利人要求时，从 `modules.json` 的 `repos` 删除该仓库（`categories` 中的对应项可一并清理），下次更新时从索引移除。已安装的用户不受影响，只是不再收到更新。

多模块仓库只撤下一个模块时，在新 Release 中移除对应一级目录即可。索引任务会在多模块根目录清单完整且能发现模块时移除该目录的所有 API 槽；仍在目录中的模块保留旧 API 槽。根目录读取失败、不完整或被截断时不撤下，单个模块拉取失败也不会把它撤下。`--reuse-tags` 不扫描目录，不判断撤下。

## 采集订阅

`subscriptions/cms.json` 是官方维护的采集站订阅，在应用「订阅」页导入下面任一地址即可：

- https://raw.githubusercontent.com/zhao-zg/index/main/subscriptions/cms.json
- https://cdn.jsdelivr.net/gh/zhao-zg/index@main/subscriptions/cms.json

只收录 MacCMS 采集接口，同一后台的镜像只留一条（非凡、卧龙、无尽这类多域名镜像不重复收）。应用导入订阅时会逐个探测站点，连不上的自动跳过，所以列表里可以保留暂时失效的接口。维护时用 `python3 scripts/check_subscription.py subscriptions/cms.json --probe` 查看哪些已经不通，长期失效的再删。推送后工作流会校验格式并清理 CDN 缓存。

> AI生成

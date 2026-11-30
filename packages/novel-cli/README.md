# novel-cli · Agent 终端接口

双产品线里的 **Agent 版**入口。与桌面版共用同一份数据目录，通过常驻服务调用内核。

完整设计见 [`docs/ARCHITECTURE_dual_product.md`](../../docs/ARCHITECTURE_dual_product.md)。

## 为什么不是随便一个命令行

Agent 调用工具时的真实需求：

| 需求 | 本 CLI 的应对 |
|---|---|
| 结果要能被程序解析 | 默认输出 JSON 信封 `{"ok","data","error","meta"}` |
| 成功与失败同构 | 失败也是同一个信封，`ok:false` + `error` |
| 靠退出码判断成败 | 0 成功 / 1 运行时失败 / 2 用法错误 / 3 服务不可达 |
| 不想每次重启进程 | `novel serve` 起常驻服务，后续命令复用模型连接与缓存 |
| 出了新接口不能卡住 | `novel api <METHOD> <path>` 通用逃生口 |

## 用法

```bash
# 起常驻服务（就绪后返回，把定位信息写进 <数据根>/service.json）
novel serve --detach

novel health                     # 探活
novel status                     # 系统状态
novel overview                   # 首页总览
novel books                      # 书籍列表
novel assets --kind voice --limit 20
novel doctor                     # 环境自检

# 逃生口：任何 HTTP 接口都能直接打
novel api GET /api/overview
novel api POST /api/writing/projects --body '{"name":"新项目"}'

novel stop                       # 停掉 serve 启动的服务
```

## 数据目录

优先级：`--data-dir` > `NOVEL_LAB_DATA_DIR` > `XUAN_DATA_DIR` > 平台默认
（Windows：`%LOCALAPPDATA%\暮冬念春`）。

与桌面版**共用**同一目录，所以 Agent 拆好的书，创作者打开桌面端即可见。

## 退出码

| 码 | 含义 | 典型场景 |
|---|---|---|
| 0 | 成功 | 正常返回 |
| 1 | 运行时失败 | 接口返回业务错误、404 |
| 2 | 用法错误 | 参数缺失、`--body` 不是合法 JSON |
| 3 | 服务不可达 | 没 `serve`、进程已退出、端口不通 |

## 安装（开发期）

无需安装，直接：

```bash
set PYTHONPATH=packages\novel-cli\src
python -m novel_cli --help
```

需要 `novel` 命令时再 `pip install -e packages/novel-cli`。

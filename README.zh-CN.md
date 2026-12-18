<p align="center"><img src="static/logo.svg" width="88" alt="Server Monitor logo"></p>

# Server Monitor

[English](README.md) | **简体中文**

在本机跑的监控面板：通过 SSH 读 Linux 服务器和集群，通过 HTTP 检查网站。只用 Python 标准库和系统自带的 `ssh`。

```bash
python3 server.py
```

然后打开 http://127.0.0.1:8765 。面板只监听本机，别的机器访问不到。

**在手机上看：**`ios/` 里有一个 [iOS App](#ios-app)，在 iPhone 或 iPad 上显示同样的服务器。启动监控时加上 `--listen` 就能让它连进来。

## 模版

每个被监控的对象都由一个模版生成。模版是 `templates/` 下的一个 JSON 文件，文件名就是模版名。

| 模版 | 适用于 | 显示什么 |
|---|---|---|
| `ssh` | 直接登录的单台 Linux 机器 | CPU、内存、负载、网络、磁盘、本机 GPU 及每张卡上是谁的程序、占用最高的进程、你自己的每个 vLLM 服务的 tok/s 和它所在的卡 |
| `slurm` | Slurm 集群的 login node | 你的作业（含排队时长）、最近结束的作业、新作业的预计等待时间、全集群各型号卡的空闲情况；每小时在你的作业里读一次卡的真实利用率；login node 自身指标折叠 |
| `pbs` | PBS Professional / OpenPBS 的 login node | 你的作业（`qstat`）、最近结束的作业、全集群 GPU 空闲情况（`pbsnodes`）；login node 自身指标折叠 |
| `website` | 博客等静态网站 | 是否在线、响应时间、TLS 证书还剩几天、RSS/Atom 里最新一篇文章的日期 |

## 添加

**在页面上**：右上角选模版，输入目标（SSH 别名或 `user@host`；网站填网址），回车。

**改配置文件**：编辑 `config.json`，然后重启监控。这个文件是你自己的服务器列表，不进版本库；第一次可以从 `config.example.json` 复制一份，或者直接在页面上添加，它会自动生成。

```json
{
  "servers": [
    { "name": "cluster", "template": "slurm", "target": "mycluster" },
    { "name": "gpu-box", "template": "ssh",   "target": "gpu-box" },
    { "name": "blog", "template": "website", "target": "https://example.com",
      "options": { "paths": ["/", "/about/"], "interval": 300 } }
  ]
}
```

- `name`：卡片标题，不能重复。同一台机器可以用不同名字、不同模版加两次。
- `target`：SSH 模版填 `ssh` 后面跟的那个名字；网站模版填网址。
- `options`：可选，只写想覆盖的项，其余沿用模版。

**模版选错了？** 用 `ssh` 模版加的机器如果其实装了 Slurm 或 PBS，卡片上会出现一条提示和一个按钮，点一下就换成对应的模版，名字、目标和参数都保留。点 Dismiss 则在这个浏览器里不再对这张卡片提示。

参数的优先级是：`config.json` 里这台的 `options` > 模版的 `options` > 内置默认值。

## 自己做模版

复制一个现有文件改名即可，比如 `templates/slurm.json` → `templates/slurm-slow.json`，改里面的 `label` 和 `options`。新模版不用重启就会出现在页面的下拉框里；已经在跑的服务器要重启监控才会用上改过的参数。

```json
{
  "label": "下拉框里显示的名字",
  "description": "选中时显示的一句说明",
  "kind": "ssh",
  "target": "输入框的提示文字",
  "order": 25,
  "options": { "scheduler": "slurm", "scheduler_every": 300, "gpu_check_every": 0 }
}
```

`kind` 只能是 `ssh` 或 `http`，它决定下面哪一组参数可用。JSON 写错或 `kind` 不对时，页面顶部会提示是哪个文件。

### `kind: "ssh"` 的参数

| 参数 | 默认 | 含义 |
|---|---|---|
| `interval` | 5 | 每隔几秒读一次机器自身的指标（最小 2） |
| `fallback_target` | `""` | 备用的 SSH 别名：`target` 连不上时改用它，比如不在服务器所在网络时走跳板机的那个别名。能直连时会自动切回去 |
| `direct_retry_every` | 300 | 走备用线路期间，每隔几秒试一次直连（最小 30） |
| `scheduler` | `"none"` | 调度器：`none`、`slurm`、`pbs`，或 `auto`（机器上有哪个用哪个） |
| `scheduler_every` | 60 | 每隔几秒查一次调度器（最小 15）。login node 是共用的，别设太小 |
| `gpu_check_every` | 3600 | 仅 Slurm：每隔几秒在你正在跑的 GPU 作业里跑一次 `nvidia-smi`；`0` 表示不自动读（页面上的按钮仍可手动读），非零时最小 300 |
| `finished_hours` | 24 | 仅 Slurm："最近结束的作业"往回看多少小时 |
| `queue_estimate_every` | 1800 | 仅 Slurm：每隔几秒估一次"现在提交要等多久"；`0` 表示不估，非零时最小 300 |
| `queue_estimate_cpus` / `queue_estimate_mem_gb` | 8 / 32 | 仅 Slurm：估计时假设的作业大小（另加 1 张卡，时长取分区上限）。改成你平时提交的规格，估计才贴近你的情况 |
| `queue_estimate_partitions` | `[]` | 仅 Slurm：只估这些分区，比如 `["gpu", "gpu-long"]`；`[]` 表示所有带 GPU 节点的分区 |
| `queue_history_days` | 30 | 仅 Slurm：统计你自己过去多少天的作业实际排了多久（和上面的估计一起刷新）；`0` 关闭 |
| `pbs_gpu_group` | `"queue"` | 仅 PBS：GPU 节点按节点的哪个属性分组，比如 `queue` 或 `resources_available.gpu_type`；`""` 表示不分组 |
| `fold_node` | `null` | 是否把机器自身的指标折叠起来；`null` 表示有调度器时折叠 |
| `processes` | 8 | "Top processes" 显示几行（1–30） |
| `disk_warn` / `disk_critical` | 80 / 90 | 磁盘占用到百分之多少标黄、标红 |

### `kind: "http"` 的参数

| 参数 | 默认 | 含义 |
|---|---|---|
| `interval` | 60 | 每隔几秒检查一次（最小 10） |
| `paths` | `["/"]` | 要检查的页面，最多 10 个；第一个决定在线还是掉线 |
| `expect_status` | 200 | 算作正常的状态码 |
| `expect_text` | `""` | 第一个页面里必须出现的文字；留空不检查 |
| `timeout` | 10 | 多少秒没响应算失败（2–30） |
| `slow_ms` | 2000 | 响应超过多少毫秒标为慢 |
| `cert_warn_days` | 14 | 证书剩余天数少于这个值时提醒 |
| `feed` | `"auto"` | 用来找"最新文章"的 RSS/Atom：`auto` 从首页的 `<link rel="alternate">` 自动发现，`""` 关闭，或写路径如 `/index.xml` |

## 各模版的前提和限制

- **模型服务（vLLM）的 tok/s**：SSH 类模版会自动发现你这个账号在机器上跑的 vLLM 服务（看进程里的 `vllm serve … --port N`），每次刷新读一次它在 `localhost:N/metrics` 上的计数器，不向模型发请求。卡片上显示：所有请求合计的生成速度、单个请求的速度、正在跑和排队的请求数、KV 缓存占用和前缀缓存命中率。只看得到你自己账号的服务（每台机器最多 4 个）；集群上跑在计算节点里的服务从 login node 看不到。

- **模型服务在哪张卡上**：每个服务的标题旁标出它所在的卡（如 `GPU 3`）以及这张卡的占用和显存，GPU 列表里对应的那一行标出服务的端口。依据是 `nvidia-smi` 列出的每张卡上的程序，再追溯到启动它们的服务，所以显示的是真正在用的卡，而不是服务被允许看到的卡。看不到卡上程序的环境（比如某些容器）里不会标卡。

- **备用线路（跳板机）**：在 `config.json` 里给某一台加 `"options": {"fallback_target": "别名"}`。直连没有应答时监控改走这个别名，卡片标题旁会出现 `via 别名`；之后每 5 分钟试一次直连，通了就切回来。如果跳板机除了密钥还要密码，监控不会替你输入，试一次之后就不再重试：卡片会提示你在终端里跑一次 `ssh -fN 别名` 登录，之后监控复用这条连接（前提是该别名在 `~/.ssh/config` 里配了 `ControlMaster` / `ControlPath` / `ControlPersist`）。

- **所有 SSH 模版**：只支持 Linux；只用密钥登录，不会弹密码或 2FA 提示，从终端启动、线路经过 `ProxyJump` 时也一样。需要密码或 2FA 的机器，先在终端里开一个共享连接（`ControlMaster`），监控会复用它。连不上时会逐步拉长重试间隔，最长 5 分钟。
- **slurm 的预计等待**有两个数，并排显示：
  - **Slurm 的演算**：用 `sbatch --test-only` 问调度器"这样一个作业现在提交，最早什么时候开始"，每个"分区 × 卡型号"问一次。只演算、不提交，但每问一次会用掉一个作业号。它假设所有正在跑的作业都用满时限，所以常常比实际悲观得多；另一方面它不考虑排在你前面的其他人，所以也可能偏乐观。当作粗略参考。
  - **你自己的记录**：从 Slurm 记账里读你过去 30 天的作业，统计从提交到开始实际等了多久（中位数、最长、作业数）。只能看到你自己的作业。
  - 你的账号没有权限的分区，第一次被拒绝后就不再问了。
- **slurm**：读卡是在你自己的作业里起一个几秒钟的小步骤（`srun --jobid … --overlap`），只看得到作业自己的卡。作业的"内存用量"是 Slurm 记账的数字，包含文件缓存；读卡时会顺带读出其中有多少是缓存，页面只对缓存以外的部分报警。
- **pbs**：需要 `qstat -f -F json`（PBS Professional 14 及以上、OpenPBS）；Torque 不支持。没有"作业内读卡"，卡的真实利用率看不到。**这个模版只在模拟数据上测过，还没连过真实的 PBS 集群。**
- **website**：请求从这台电脑发出，测的是从你这里看到的可用性和速度。可用率从监控启动时算起，重启会清零。

## iOS App

`ios/` 里是一个 SwiftUI App，在 iPhone 或 iPad 上显示同样的服务器。采集（SSH、网站检查）仍由 Mac 完成；App 打开时每 5 秒读一次监控的状态。

1. 启动监控，让手机能连上：

   ```bash
   python3 server.py --listen 100.x.y.z     # 这台 Mac 的 Tailscale 地址（在 Tailscale 菜单里看）
   ```

   它会打印地址和一个访问令牌。App 用单独的端口 8766（面板端口加一，可用 `--app-port` 改），这个端口上的每个请求都必须带令牌。`--listen 0.0.0.0` 则在 Mac 所在的所有网络上为 App 提供服务，手机在同一个 Wi-Fi 时用。
2. 用 Xcode 打开 `ios/ServerMonitor.xcodeproj`，在 Signing & Capabilities 里选你的 Team，运行到手机上（iOS 17 及以上）。不想让 Team 进版本库的话，改为在 `ios/Local.xcconfig` 里写 `DEVELOPMENT_TEAM = …`，这个文件 git 会忽略。
3. 在 App 里填入地址和令牌。

App 能做的事：查看、对掉线的服务器点重试、让 Slurm 集群立刻读一次你作业的卡。添加、删除服务器和切换模版仍然只能在网页面板上做，面板保留自己的端口，依旧只在 Mac 本机可访问。不加 `--listen` 时没有 App 端口：只有本机能访问。

- **明文 HTTP**：监控本身不加密，在共用的 Wi-Fi 上，能抓包的人可以看到令牌和你服务器的数据。走 Tailscale 时连接由 Tailscale 加密，优先用它的地址。
- **令牌**在第一次带 `--listen` 启动时生成，存在 `server.py` 旁边的 `remote-token` 里，不进版本库。删掉这个文件再重启就换一个新的。手机上令牌存在钥匙串里。
- **只在打开时刷新**：没有通知，也没有小组件；iOS 不允许 App 在后台持续轮询。
- **免费 Apple ID**：用免费账号装的 App 7 天后会打不开，需要从 Xcode 再运行一次。

## 命令行

```bash
python3 server.py --port 9000              # 换端口
python3 server.py --interval 30            # 所有模版统一用 30 秒间隔
python3 server.py slurm=mycluster website=https://example.com   # 启动时顺便添加
python3 server.py --listen 100.x.y.z       # 同时在这个地址为 iOS App 提供服务（端口 8766，需令牌）
```

趋势图和可用率都只存在内存里，重启后重新开始；服务器列表存在 `config.json`。

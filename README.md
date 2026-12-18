<p align="center"><img src="static/logo.svg" width="88" alt="Server Monitor logo"></p>

# Server Monitor

**English** | [简体中文](README.zh-CN.md)

A monitoring dashboard that runs on your own computer: it reads Linux servers and clusters over SSH and checks websites over HTTP. It uses only the Python standard library and the system's own `ssh`.

```bash
python3 server.py
```

Then open http://127.0.0.1:8765. The dashboard listens on this computer only; other machines cannot reach it.

**On your phone:** `ios/` holds an [iOS app](#ios-app) that shows the same servers on an iPhone or iPad. Start the monitor with `--listen` to let it in.

## Templates

Everything you monitor is built from a template. A template is a JSON file in `templates/`, and the file name is the template's name.

| Template | For | Shows |
|---|---|---|
| `ssh` | One Linux machine you log in to directly | CPU, memory, load, network, disks, its GPUs and whose programs are on each card, the busiest processes, and for each of your own vLLM servers its tokens per second and the card it runs on |
| `slurm` | The login node of a Slurm cluster | Your jobs (with how long they queued), recently finished jobs, the expected wait for a new job, and free cards by type across the cluster; reads your cards' real utilisation inside your jobs once an hour; the login node's own stats are folded away |
| `pbs` | The login node of a PBS Professional / OpenPBS cluster | Your jobs (`qstat`), recently finished jobs, and free GPUs across the cluster (`pbsnodes`); the login node's own stats are folded away |
| `website` | A static site such as a blog | Whether it is up, response time, days left on the TLS certificate, and the date of the newest post in its RSS/Atom feed |

## Adding something to monitor

**On the page:** pick a template at the top right, type the target (an SSH alias or `user@host`; a web address for a site) and press Enter.

**In the config file:** edit `config.json`, then restart the monitor. This file is your own list of servers and is kept out of the repository. Start from a copy of `config.example.json`, or just add something on the page and the file is created for you.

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

- `name`: the card's title; it must be unique. The same machine can be added twice under different names and templates.
- `target`: for SSH templates, whatever you would type after `ssh`; for the website template, the address.
- `options`: optional. List only what you want to override; the rest comes from the template.

**Picked the wrong template?** When a machine added with the `ssh` template turns out to run Slurm or PBS, its card shows a hint with a button that switches it to the matching template, keeping its name, target and options. Dismiss hides the hint for that card in this browser.

Options are resolved in this order: the server's own `options` in `config.json`, then the template's `options`, then the built-in defaults.

## Writing your own template

Copy an existing file under a new name, for example `templates/slurm.json` to `templates/slurm-slow.json`, and change its `label` and `options`. A new template appears in the page's menu without a restart; servers that are already running pick up changed options when the monitor restarts.

```json
{
  "label": "Name shown in the menu",
  "description": "One sentence shown when it is selected",
  "kind": "ssh",
  "target": "Hint text for the input box",
  "order": 25,
  "options": { "scheduler": "slurm", "scheduler_every": 300, "gpu_check_every": 0 }
}
```

`kind` must be `ssh` or `http`, and decides which of the two option sets below applies. When a file is not valid JSON or its `kind` is wrong, the page says which file at the top.

### Options for `kind: "ssh"`

| Option | Default | Meaning |
|---|---|---|
| `interval` | 5 | Seconds between readings of the machine's own stats (minimum 2) |
| `fallback_target` | `""` | A second SSH alias to use when `target` does not answer, for example one that goes through a jump host when you are off the server's network. The monitor switches back by itself when the direct route works again |
| `direct_retry_every` | 300 | While on the fallback route, seconds between checks of the direct route (minimum 30) |
| `scheduler` | `"none"` | `none`, `slurm`, `pbs`, or `auto` (whichever the machine has) |
| `scheduler_every` | 60 | Seconds between scheduler queries (minimum 15). Login nodes are shared, so keep this modest |
| `gpu_check_every` | 3600 | Slurm only: seconds between `nvidia-smi` readings inside your running GPU jobs. `0` turns the automatic reading off (the button on the page still works); otherwise the minimum is 300 |
| `finished_hours` | 24 | Slurm only: how far back "finished jobs" looks |
| `queue_estimate_every` | 1800 | Slurm only: seconds between estimates of how long a job submitted now would wait. `0` turns it off; otherwise the minimum is 300 |
| `queue_estimate_cpus` / `queue_estimate_mem_gb` | 8 / 32 | Slurm only: the size of the job the estimate assumes (plus one card, for the partition's full time limit). Set these to what you usually ask for, so the estimate matches your case |
| `queue_estimate_partitions` | `[]` | Slurm only: estimate only these partitions, for example `["gpu", "gpu-long"]`. `[]` means every partition with GPU nodes |
| `queue_history_days` | 30 | Slurm only: how many days back to measure how long your own jobs really waited (refreshed together with the estimate). `0` turns it off |
| `pbs_gpu_group` | `"queue"` | PBS only: the node attribute GPU nodes are grouped by, such as `queue` or `resources_available.gpu_type`. `""` means one group |
| `fold_node` | `null` | Whether the machine's own stats are folded away. `null` folds them when a scheduler is shown |
| `processes` | 8 | Rows in "Top processes" (1 to 30) |
| `disk_warn` / `disk_critical` | 80 / 90 | Percentage full at which a disk is flagged High and Critical |

### Options for `kind: "http"`

| Option | Default | Meaning |
|---|---|---|
| `interval` | 60 | Seconds between checks (minimum 10) |
| `paths` | `["/"]` | Pages to fetch, at most 10. The first one decides Online or Down |
| `expect_status` | 200 | The status code that counts as healthy |
| `expect_text` | `""` | Text that must appear on the first page. Empty means no check |
| `timeout` | 10 | Seconds without an answer before a request counts as failed (2 to 30) |
| `slow_ms` | 2000 | Responses slower than this many milliseconds are flagged Slow |
| `cert_warn_days` | 14 | Flag the certificate when it has fewer days left than this |
| `feed` | `"auto"` | The RSS/Atom feed used for "latest post": `auto` finds it from the home page's `<link rel="alternate">`, `""` turns it off, or give a path such as `/index.xml` |

## What each part needs, and its limits

- **Tokens per second of model servers (vLLM):** SSH templates find the vLLM servers your account runs on the machine (processes like `vllm serve … --port N`) and read each one's counters at `localhost:N/metrics` on every refresh. No request is sent to the model. The card shows the generation speed of all requests together, the speed of a single request, requests running and waiting, how full the KV cache is, and the prefix-cache hit rate. Only your own account's servers are seen (at most four per machine), and a server running inside a cluster's compute node cannot be seen from the login node.

- **Which card a model server is on:** the server's heading names its card or cards (`GPU 3`) with that card's load and memory, and the card's row in the GPU list names the server's port. This comes from the programs `nvidia-smi` lists on each card, traced back to the server that started them, so it shows the cards really in use rather than the ones the server was allowed to see. Where the programs on a card cannot be seen, as in some containers, no card is named.

- **Fallback route (jump host):** give a server `"options": {"fallback_target": "alias"}` in `config.json`. When the direct route does not answer, the monitor uses that alias instead and the card's title line shows `via alias`. It checks the direct route every 5 minutes and switches back when it works. If the jump host wants a password as well as a key, the monitor does not type it, tries once and then stops trying: the card asks you to run `ssh -fN alias` once in a terminal, and the monitor then reuses that connection. This needs `ControlMaster`, `ControlPath` and `ControlPersist` set for the alias in `~/.ssh/config`.

- **All SSH templates:** Linux only. Logins use keys; the monitor never shows a password or 2FA prompt, also when it was started from a terminal and the route goes through a `ProxyJump`. For a machine that needs one, open a shared connection (`ControlMaster`) from a terminal first and the monitor reuses it. When a host cannot be reached, retries are spaced further and further apart, up to 5 minutes.
- **slurm, expected wait:** two numbers, side by side.
  - **Slurm's estimate:** `sbatch --test-only` asks the scheduler when such a job would start if submitted now, once per partition and card type. Nothing is submitted, though each question uses up a job number. It assumes every running job uses its whole time limit, so it is often far more pessimistic than what happens; on the other hand it ignores the people queued ahead of you, so it can also be optimistic. Treat it as a rough guide.
  - **Your own record:** from Slurm's accounting, how long your jobs of the last 30 days really waited from submission to start (median, longest, number of jobs). Only your own jobs are visible.
  - A partition your account may not use is skipped after the first refusal.
- **slurm, cards and memory:** the card reading is a short job step inside your own job (`srun --jobid … --overlap`), which sees only that job's cards. A job's memory figure is Slurm's own and includes file cache; the card reading also finds out how much of it is cache, and the page warns only about the rest.
- **pbs:** needs `qstat -f -F json` (PBS Professional 14 or later, OpenPBS). Torque is not supported. There is no in-job card reading, so real card utilisation is not shown. **This template has only been tested against simulated data, not a real PBS cluster.**
- **website:** requests come from this computer, so availability and speed are as seen from where you are. Availability counts from when the monitor started and resets on restart.

## iOS app

`ios/` holds a SwiftUI app that shows the same servers on an iPhone or iPad. The Mac keeps doing the work (SSH, the website checks); the app reads the monitor's state every 5 seconds while it is open.

1. Start the monitor so that the phone can reach it:

   ```bash
   python3 server.py --listen 100.x.y.z     # this Mac's Tailscale address (see the Tailscale menu)
   ```

   It prints the address and an access token. The app gets a port of its own, 8766 (one above the dashboard's; `--app-port` changes it), and every request on it must carry the token. `--listen 0.0.0.0` serves the app on every network the Mac is on instead, for a phone on the same Wi-Fi.
2. Open `ios/ServerMonitor.xcodeproj` in Xcode, pick your team under Signing & Capabilities, and run it on your phone (iOS 17 or later). To keep your team out of version control, put `DEVELOPMENT_TEAM = …` in `ios/Local.xcconfig` instead, which git ignores.
3. In the app, enter the address and the token.

The app can look, retry a server that is down, and ask a Slurm cluster to read your jobs' cards now. Adding and removing servers and switching templates stay on the dashboard, which keeps its own port and still answers only on the Mac itself. Without `--listen` there is no app port: the monitor is reachable from this computer only.

- **Plain HTTP:** the monitor does not encrypt, so on a shared Wi-Fi someone who can watch the network could read the token and your servers' numbers. Over Tailscale the connection is encrypted by Tailscale; prefer that address.
- **The token** is made on the first start with `--listen` and kept in `remote-token` next to `server.py`, outside version control. Delete the file and restart to get a new one. On the phone it is stored in the keychain.
- **Only while open:** there are no notifications and no widget; iOS does not let the app keep asking in the background.
- **Free Apple ID:** an app installed with a free account stops opening after 7 days until you run it from Xcode again.

## Command line

```bash
python3 server.py --port 9000              # another port
python3 server.py --interval 30            # one 30-second interval for every template
python3 server.py slurm=mycluster website=https://example.com   # also add these at start
python3 server.py --listen 100.x.y.z       # also serve the iOS app at this address (port 8766, with a token)
```

Trends and availability are kept in memory only and start again after a restart. The list of servers is saved in `config.json`.

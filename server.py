#!/usr/bin/env python3
"""Server Monitor: watches servers and websites and serves a local dashboard.

Each monitored thing is a "server" built from a template in templates/*.json:
Linux machines and clusters are read over the system `ssh` (your ~/.ssh/config,
keys and agent all apply); websites are checked over HTTP from this machine.
No third-party dependencies. Run:  python3 server.py      See README.md.
"""
import argparse
import hmac
import http.client
import json
import os
import re
import secrets
import socket
import ssl
import statistics
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from collections import deque
from datetime import datetime
from email.utils import parsedate_to_datetime
from html import unescape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urljoin, urlparse

ROOT = Path(__file__).resolve().parent
TEMPLATE_DIR = ROOT / "templates"
HISTORY_POINTS = 360          # trend length: 30 min at 5 s, 6 h at 60 s
MAX_BACKOFF = 300             # seconds between retries once a host keeps failing
GPU_CHECK_JOBS = 8            # at most this many jobs are looked into per card reading
HOST_RE = re.compile(r"^([A-Za-z0-9_][A-Za-z0-9._-]*@)?[A-Za-z0-9_][A-Za-z0-9._-]*$")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@-]{0,63}$")

# Every option a template (or a server in config.json) may set, with its default.
DEFAULTS = {
    "ssh": {
        "interval": 5,              # seconds between readings of the machine itself
        "fallback_target": "",      # second SSH alias to use when the target does not answer, e.g. one that
                                    # goes through a jump host for when you are off the server's network
        "direct_retry_every": 300,  # while on the fallback: seconds between checks of the direct route
        "scheduler": "none",        # none | slurm | pbs | auto (use whichever the host has)
        "scheduler_every": 60,      # seconds between scheduler queries
        "gpu_check_every": 3600,    # Slurm: seconds between nvidia-smi readings inside your jobs; 0 = never
        "finished_hours": 24,       # how far back "finished jobs" looks
        "queue_estimate_every": 1800,   # Slurm: seconds between "when would a new job start?" dry runs; 0 = never
        "queue_estimate_cpus": 8,       # Slurm: the dry-run job asks for 1 card plus this many CPUs...
        "queue_estimate_mem_gb": 32,    # ...and this much memory, for the partition's full time limit
        "queue_estimate_partitions": [],  # Slurm: only these partitions; [] = every partition with GPU nodes
        "queue_history_days": 30,       # Slurm: how far back to look at how long your own jobs really waited; 0 = off
        "pbs_gpu_group": "queue",   # PBS: node attribute that GPU nodes are grouped by; "" = one group
        "processes": 8,             # rows in "Top processes"
        "disk_warn": 80,            # % full that gets flagged High
        "disk_critical": 90,        # % full that gets flagged Critical
        "fold_node": None,          # fold the machine's own stats; null = fold when a scheduler is shown
    },
    "http": {
        "interval": 60,             # seconds between checks
        "paths": ["/"],             # pages to fetch; the first one decides Online / Down
        "expect_status": 200,       # status code that counts as healthy
        "expect_text": "",          # text that must appear on the first page; "" = don't check
        "timeout": 10,              # seconds before a request counts as failed
        "slow_ms": 2000,            # slower than this gets flagged Slow
        "cert_warn_days": 14,       # flag the TLS certificate when it has fewer days left
        "feed": "auto",             # RSS/Atom feed for "latest post": auto | "" (off) | a path like /index.xml
    },
}

# Runs on the remote host through `sh -s`. Read-only: /proc, df, ps, who, nvidia-smi
# and the scheduler's own query commands. The only thing it starts is the optional
# short nvidia-smi step inside your own running Slurm jobs.
REMOTE_SCRIPT = r"""
export LC_ALL=C
sec() { echo "@@$1"; }
t() { if command -v timeout >/dev/null 2>&1; then timeout 6 "$@"; else "$@"; fi; }
ts() { if command -v timeout >/dev/null 2>&1; then timeout 20 "$@"; else "$@"; fi; }
have() { command -v "$1" >/dev/null 2>&1; }
sec host; hostname 2>/dev/null
sec os; (. /etc/os-release 2>/dev/null && echo "$PRETTY_NAME"); uname -sr
sec uptime; cat /proc/uptime 2>/dev/null
sec loadavg; cat /proc/loadavg 2>/dev/null
sec ncpu; (nproc 2>/dev/null || grep -c '^processor' /proc/cpuinfo)
sec cpu; grep '^cpu ' /proc/stat 2>/dev/null
sec mem; grep -E '^(MemTotal|MemAvailable|MemFree|Buffers|Cached|SwapTotal|SwapFree):' /proc/meminfo 2>/dev/null
sec df; t df -PkT -x tmpfs -x devtmpfs -x squashfs -x efivarfs 2>/dev/null
sec net; cat /proc/net/dev 2>/dev/null
sec users; who 2>/dev/null | wc -l
sec procs; ps -eo pid=,user:32=,pcpu=,pmem=,args= --sort=-pcpu 2>/dev/null | grep -v 'ps -eo pid=,user' | head -n "$NPROC" | cut -c1-300
sec gpu; have nvidia-smi && t nvidia-smi --query-gpu=index,name,utilization.gpu,memory.used,memory.total,temperature.gpu,uuid --format=csv,noheader,nounits 2>/dev/null
# Who is on each card: the programs nvidia-smi lists per card, with the user each one runs as.
apps=""; apps_rc=1
if have nvidia-smi; then apps=$(t nvidia-smi --query-compute-apps=gpu_uuid,pid,used_memory --format=csv,noheader,nounits 2>/dev/null); apps_rc=$?; fi
# For this account's own programs, the programs that started them too (a model server holds its
# card through a helper it starts), so a card can be matched to the server that uses it.
self=$(id -un 2>/dev/null)
sec gpu_apps; printf '%s\n' "$apps" | while IFS=, read -r uuid pid mem; do
  pid=$(printf %s "$pid" | tr -d ' '); [ -n "$pid" ] || continue
  who=$(ps -o user:32= -p "$pid" 2>/dev/null | head -n 1 | tr -d ' ')
  up=""; p=$pid
  if [ -n "$self" ] && [ "$who" = "$self" ]; then for n in 1 2 3 4; do
    p=$(ps -o ppid= -p "$p" 2>/dev/null | tr -d ' '); case "$p" in ''|0|1) break;; esac; up="$up $p"
  done; fi
  echo "$uuid,$pid,$mem,${who:-?},$up"
done
# Whether that lookup itself worked: a lookup that failed or timed out must not read as "nobody is on the card".
sec gpu_apps_rc; echo $apps_rc

# Model servers: every vLLM server this account runs here, read from its own /metrics page
# on localhost (the counters only; no request is sent to the model).
sec llm
vs=$(ps -u "$(id -un)" -o pid=,args= 2>/dev/null | grep -E '[v]llm serve' | awk '{for(i=2;i<=NF;i++){p="";if($i=="--port")p=$(i+1);else if($i~/^--port=/)p=substr($i,8);if(p~/^[0-9]+$/)print p,$1}}')
for port in $(printf '%s\n' "$vs" | awk '{print $1}' | sort -u | head -n 4); do
echo "port $port"
echo "pids $(printf '%s\n' "$vs" | awk -v p="$port" '$1==p{printf "%s ",$2}')"
curl -s -m 3 "http://127.0.0.1:$port/metrics" 2>/dev/null | awk '/^vllm:/{n=$1; sub(/\{.*/,"",n); v[n]+=$NF; if(m==""&&match($0,/model_name="[^"]*"/))m=substr($0,RSTART+12,RLENGTH-13)} END{if(m!="")print "model "m; for(k in v)if(k~/^vllm:(generation_tokens_total|prompt_tokens_total|num_requests_running|num_requests_waiting|request_success_total|kv_cache_usage_perc|gpu_cache_usage_perc|prefix_cache_queries_total|prefix_cache_hits_total|inter_token_latency_seconds_sum|inter_token_latency_seconds_count|time_per_output_token_seconds_sum|time_per_output_token_seconds_count|time_to_first_token_seconds_sum|time_to_first_token_seconds_count)$/)printf "%s %.4f\n",k,v[k]}'
done

sched=$SCHED
if [ "$sched" = auto ]; then
  if have squeue; then sched=slurm; elif have qstat && have pbsnodes; then sched=pbs; else sched=none; fi
fi
sec sched; echo "$sched"
sec sched_found; if have squeue; then echo slurm; elif have qstat && have pbsnodes; then echo pbs; else echo none; fi
me=$(id -un)

if [ -n "$WANT_SCHED" ] && [ "$sched" = slurm ]; then
if ! have squeue; then sec sched_error; echo "This template expects Slurm, but squeue was not found on this host."; else
sec slurm_user; echo "$me"
sec slurm_jobs; ts squeue -h -u "$me" -o '%A|%i|%P|%T|%M|%l|%L|%N|%r|%b|%C|%m|%S|%V|%j' 2>/dev/null; rc=$?
sec slurm_rc; echo $rc
sec slurm_now; date +%Y-%m-%dT%H:%M:%S
sec slurm_sstat; ids=$(ts squeue -h -u "$me" -t R -o %A 2>/dev/null | sort -u | paste -sd, -); [ -n "$ids" ] && ts sstat -a -n -P -j "$ids" --format=JobID,TRESUsageInTot 2>/dev/null
sec slurm_nodes; ts scontrol show node -o 2>/dev/null | awk '/gres\/gpu/{o="";for(i=1;i<=NF;i++)if($i~/^(NodeName|State|Partitions|CfgTRES|AllocTRES)=/)o=o" "$i;print o}'
if [ -n "$WANT_GPU" ]; then
sec slurm_gpu
for j in $(squeue -h -u "$me" -t R -o '%A %b' 2>/dev/null | awk '$2 ~ /gpu/{print $1}' | head -n 8); do
echo "job $j"
timeout 40 srun --jobid="$j" --overlap --quiet -N1 -n1 sh -c 'for i in 1 2 3 4 5; do nvidia-smi --query-gpu=index,name,utilization.gpu,memory.used,memory.total,temperature.gpu --format=csv,noheader,nounits; sleep 1; done; d=/sys/fs/cgroup$(sed -n "s/^0:://p" /proc/self/cgroup | sed -E "s#/step_[^/]+.*##"); grep -E "^(anon|file|shmem) " "$d/memory.stat" 2>/dev/null | sed "s/^/mem /"' 2>/dev/null
done
fi
if [ -n "$WANT_WAIT" ]; then
# "If I submitted now, when would it start?" asked with sbatch --test-only, which runs the
# scheduler's own calculation and submits nothing. One dry run per partition x card type.
sec slurm_wait
ts scontrol show node -o 2>/dev/null | awk '/gres\/gpu/{p="";c="";for(i=1;i<=NF;i++){if($i~/^Partitions=/)p=substr($i,12);if($i~/^CfgTRES=/)c=substr($i,9)} n=split(c,a,",");m=split(p,b,",");typed=0;for(j=1;j<=n;j++)if(a[j]~/^gres\/gpu:/){typed=1;split(a[j],k,"=");for(q=1;q<=m;q++)print b[q]" "substr(k[1],10)} if(!typed)for(q=1;q<=m;q++)print b[q]" *"}' | sort -u | while read part type; do
  if [ -n "$WAIT_PARTS" ]; then case " $WAIT_PARTS " in *" $part "*) ;; *) continue ;; esac; fi
  case " $WAIT_SKIP " in *" $part "*) continue ;; esac
  n=$((${n:-0} + 1)); [ "$n" -gt 24 ] && break
  lim=$(sinfo -h -p "$part" -o %l 2>/dev/null | head -n 1)
  if [ "$type" = "*" ]; then gres=gpu:1; else gres="gpu:$type:1"; fi
  case "$lim" in *[0-9]*) tl="-t $lim" ;; *) tl="" ;; esac
  out=$(timeout 15 sbatch --test-only -p "$part" --gres="$gres" -c "$WAIT_CPUS" --mem="$WAIT_MEM" $tl --wrap true 2>&1 | tail -n 1)
  echo "$part|$type|$lim|$out"
done
# How long this account's own jobs really waited (submit -> start), from Slurm's accounting.
sec slurm_hist; [ "$HIST_DAYS" -gt 0 ] && ts sacct -X -n -P -S "now-${HIST_DAYS}days" -E now -o Partition,ReqTRES,Submit,Start 2>/dev/null | tail -n 800
fi
sec slurm_done; ts sacct -X -n -P -S "now-${FIN_HOURS}hours" -E now -o JobID,State,Elapsed,ExitCode,End,JobName 2>/dev/null | tail -n 40
fi
fi

if [ -n "$WANT_SCHED" ] && [ "$sched" = pbs ]; then
if ! have qstat; then sec sched_error; echo "This template expects PBS, but qstat was not found on this host."; else
sec pbs_user; echo "$me"
ids=$(ts qselect -u "$me" 2>/dev/null); rc=$?
ids=$(echo "$ids" | head -n 60 | tr '\n' ' ')
sec pbs_jobs; [ -n "$(echo $ids)" ] && ts qstat -f -F json $ids 2>/dev/null
sec pbs_rc; echo $rc
old=$(ts qselect -x -s F -u "$me" 2>/dev/null | tail -n 8 | tr '\n' ' ')
sec pbs_done; [ -n "$(echo $old)" ] && ts qstat -x -f -F json $old 2>/dev/null
sec pbs_nodes; ts pbsnodes -a 2>/dev/null | awk -v key="$PBS_GROUP" '
function flush() { if (name != "" && ga + 0 > 0) print name "|" st "|" ga + 0 "|" gu + 0 "|" grp; name = ""; st = ""; ga = 0; gu = 0; grp = "" }
/^[^ \t]/ { flush(); name = $1; next }
$1 == "state" && $2 == "=" { st = $3 }
$1 == "resources_available.ngpus" { ga = $3 }
$1 == "resources_assigned.ngpus" { gu = $3 }
key != "" && $1 == key && $2 == "=" { grp = $3 }
END { flush() }'
fi
fi
sec end
"""


class CollectError(Exception):
    pass


def _num(text, cast=float):
    try:
        return cast(text)
    except (TypeError, ValueError):
        return None


def _first(lines):
    return lines[0].strip() if lines else ""


# ----------------------------------------------------------- templates -----

def load_templates():
    """templates/*.json, re-read on every call so edits apply without a restart
    (to servers added afterwards; running ones pick them up on the next start)."""
    found = {}
    for path in sorted(TEMPLATE_DIR.glob("*.json")):
        tpl = {"id": path.stem, "label": path.stem, "description": "", "kind": None,
               "target": "", "options": {}, "order": 50, "error": None}
        try:
            data = json.loads(path.read_text())
            if not isinstance(data, dict):
                raise ValueError("it must be a JSON object")
            if data.get("kind") not in DEFAULTS:
                raise ValueError('"kind" must be "ssh" or "http"')
            tpl.update(label=str(data.get("label") or path.stem), kind=data["kind"],
                       description=str(data.get("description") or ""),
                       target=str(data.get("target") or ""),
                       options=data.get("options") if isinstance(data.get("options"), dict) else {},
                       order=_num(data.get("order")) or 50)
        except (OSError, ValueError) as exc:
            tpl["error"] = "templates/%s cannot be used: %s" % (path.name, exc)
        found[path.stem] = tpl
    return found


def resolve_options(kind, *layers):
    """Defaults, then the template's options, then the server's own. Unknown keys are ignored."""
    o = dict(DEFAULTS[kind])
    for layer in layers:
        for key, value in (layer or {}).items():
            if key in o:
                o[key] = value

    def number(key, low, high=None):
        value = _num(o[key])
        value = DEFAULTS[kind][key] if value is None else value
        value = max(low, value) if high is None else max(low, min(high, value))
        o[key] = int(value) if float(value).is_integer() else value

    if kind == "ssh":
        number("interval", 2)
        number("direct_retry_every", 30)
        fb = o["fallback_target"]
        o["fallback_target"] = fb if isinstance(fb, str) and HOST_RE.match(fb) and len(fb) <= 255 else ""
        number("scheduler_every", 15)
        number("finished_hours", 1, 720)
        number("processes", 1, 30)
        number("disk_warn", 1, 100)
        number("disk_critical", 1, 100)
        number("queue_history_days", 0, 365)
        o["queue_history_days"] = int(o["queue_history_days"])
        number("queue_estimate_cpus", 1, 1024)
        number("queue_estimate_mem_gb", 1, 8192)
        o["queue_estimate_cpus"], o["queue_estimate_mem_gb"] = int(o["queue_estimate_cpus"]), int(o["queue_estimate_mem_gb"])
        gap = _num(o["queue_estimate_every"])
        o["queue_estimate_every"] = 0 if not gap or gap <= 0 else int(max(300, gap))
        parts = o["queue_estimate_partitions"] if isinstance(o["queue_estimate_partitions"], list) else []
        o["queue_estimate_partitions"] = [x for x in parts if isinstance(x, str) and re.match(r"^[A-Za-z0-9_.-]+$", x)][:20]
        gap = _num(o["gpu_check_every"])
        o["gpu_check_every"] = 0 if not gap or gap <= 0 else int(max(300, gap))
        if o["scheduler"] not in ("none", "auto", "slurm", "pbs"):
            o["scheduler"] = "none"
        if not isinstance(o["pbs_gpu_group"], str) or not re.match(r"^[A-Za-z0-9_.]*$", o["pbs_gpu_group"]):
            o["pbs_gpu_group"] = ""
        if o["fold_node"] not in (True, False):
            o["fold_node"] = None
    else:
        number("interval", 10)
        number("timeout", 2, 30)
        number("slow_ms", 1)
        number("cert_warn_days", 0)
        number("expect_status", 100, 599)
        paths = o["paths"] if isinstance(o["paths"], list) else ["/"]
        o["paths"] = [p for p in paths if isinstance(p, str) and p.startswith("/")][:10] or ["/"]
        o["expect_text"] = o["expect_text"] if isinstance(o["expect_text"], str) else ""
        o["feed"] = o["feed"] if isinstance(o["feed"], str) else "auto"
    return o


# ---------------------------------------------------------------- ssh ------

SSH_BIN = "ssh"
_control_cache = {}


def control_opts(host):
    """Connection sharing, so each poll reuses one SSH connection instead of
    logging in again. Skipped when the user's own config already sets a
    ControlPath for this host (theirs wins, including any session they opened)."""
    if host not in _control_cache:
        opts = [
            "-o", "ControlMaster=auto",
            "-o", "ControlPath=" + str(Path.home() / ".ssh" / "srvmon-%C"),
            "-o", "ControlPersist=120",
        ]
        try:
            out = subprocess.run([SSH_BIN, "-G", "--", host], stdin=subprocess.DEVNULL, capture_output=True,
                                 text=True, timeout=5).stdout
            for line in out.splitlines():
                key, _, value = line.partition(" ")
                if key == "controlpath" and value.strip().lower() != "none":
                    opts = []
        except (OSError, subprocess.SubprocessError):
            pass
        _control_cache[host] = opts
    return _control_cache[host]


def drop_shared_connection(host):
    """After a failed read, close the shared connection this monitor opened for the host, so a
    dead one (the network changed under it) is not reused. Leaves the user's own shared connections alone."""
    opts = control_opts(host)
    if opts:
        try:
            subprocess.run([SSH_BIN] + opts + ["-O", "exit", "--", host], stdin=subprocess.DEVNULL,
                           capture_output=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            pass


def shared_connection_open(host):
    """True when a shared (ControlMaster) connection to the host is open right now, either one the
    user opened under their own ControlPath or this monitor's. A local check: nothing is sent to the host."""
    try:
        return subprocess.run([SSH_BIN] + control_opts(host) + ["-O", "check", "--", host], stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=5).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


_NEEDS_LOGIN = re.compile(r"permission denied|password|too many auth|closed by unknown|keyboard-interactive", re.I)


def explain(message):
    low = message.lower()
    if "permission denied" in low:
        return message + " (key not accepted, or the host wants a password or 2FA. Set up key login, or open a shared connection from your terminal first.)"
    if "host key verification failed" in low:
        return message + " (Connect once from your terminal to accept the host key.)"
    return message


def collect(host, opts, want_sched=False, want_gpu=False, want_wait=False, skip_parts=(), connect_timeout=10):
    cmd = [SSH_BIN, "-o", "BatchMode=yes", "-o", "ConnectTimeout=%d" % connect_timeout,
           "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=2"]
    cmd += control_opts(host) + ["--", host, "sh -s"]
    # Every value below was validated by resolve_options, so it is safe to put in the script.
    header = "SCHED=%s\nNPROC=%d\nFIN_HOURS=%d\nPBS_GROUP=%s\n" % (
        opts["scheduler"], opts["processes"], opts["finished_hours"], opts["pbs_gpu_group"])
    header += "WAIT_CPUS=%d\nWAIT_MEM=%dG\nWAIT_PARTS='%s'\nWAIT_SKIP='%s'\nHIST_DAYS=%d\n" % (
        opts["queue_estimate_cpus"], opts["queue_estimate_mem_gb"], " ".join(opts["queue_estimate_partitions"]),
        " ".join(p for p in skip_parts if re.match(r"^[A-Za-z0-9_.-]+$", p)), opts["queue_history_days"])
    header += ("WANT_SCHED=1\n" if want_sched else "") + ("WANT_GPU=1\n" if want_gpu else "")
    header += "WANT_WAIT=1\n" if want_wait else ""
    limit = 150 if want_gpu or want_wait else 60 if want_sched else 30
    try:
        # No terminal for ssh to ask on. BatchMode does not reach the extra ssh that a ProxyJump
        # starts: with a terminal at hand that one stops at a password prompt nobody answers,
        # over and over. Cut off from the terminal it fails at once with a clear message.
        proc = subprocess.run(cmd, input=header + REMOTE_SCRIPT, capture_output=True,
                              text=True, errors="replace", timeout=limit, start_new_session=True,
                              env=dict(os.environ, SSH_ASKPASS_REQUIRE="never"))
    except subprocess.TimeoutExpired:
        raise CollectError("No answer within %d s" % limit)
    except OSError as exc:
        raise CollectError("Could not run ssh: %s" % exc)
    sections = split_sections(proc.stdout)
    if "end" not in sections:
        lines = [l.strip() for l in proc.stderr.splitlines() if l.strip()]
        telling = [l for l in lines if re.search(
            r"permission denied|verification failed|could not resolve|timed out|refused|no route|too many auth", l, re.I)]
        message = (telling[-1] if telling else lines[-1]) if lines else "ssh exited with code %d" % proc.returncode
        if telling and lines[-1] != telling[-1] and "closed by" in lines[-1].lower():
            message += " (through the jump host)"
        raise CollectError(explain(message))
    if not sections.get("cpu") or not sections.get("mem"):
        raise CollectError("Connected, but /proc is not readable. Only Linux servers are supported.")
    return parse(sections)


def split_sections(text):
    sections, current = {}, None
    for line in text.splitlines():
        if line.startswith("@@"):
            current = line[2:].strip()
            sections[current] = []
        elif current is not None:
            sections[current].append(line)
    return sections


def parse(s):
    raw = {}
    raw["hostname"] = _first(s.get("host", []))
    os_lines = [l.strip() for l in s.get("os", []) if l.strip()]
    raw["kernel"] = os_lines[-1] if os_lines else ""
    raw["os"] = os_lines[0] if len(os_lines) > 1 else ""
    raw["uptime"] = _num(_first(s.get("uptime", [])).split(" ")[0])
    load = _first(s.get("loadavg", [])).split()
    raw["load"] = [_num(x) for x in load[:3]] if len(load) >= 3 else None
    raw["ncpu"] = _num(_first(s.get("ncpu", [])), int) or 1
    raw["users"] = _num(_first(s.get("users", [])), int)

    # cpu  user nice system idle iowait irq softirq steal ...
    ticks = [int(x) for x in _first(s["cpu"]).split()[1:9] if x.isdigit()]
    raw["cpu_total"] = sum(ticks)
    raw["cpu_idle"] = sum(ticks[3:5])

    mem = {}
    for line in s["mem"]:
        key, _, rest = line.partition(":")
        value = _num(rest.split()[0] if rest.split() else None, int)
        if value is not None:
            mem[key] = value * 1024
    total = mem.get("MemTotal", 0)
    avail = mem.get("MemAvailable")
    if avail is None:
        avail = mem.get("MemFree", 0) + mem.get("Buffers", 0) + mem.get("Cached", 0)
    raw["mem"] = {
        "total": total, "used": max(total - avail, 0),
        "swap_total": mem.get("SwapTotal", 0),
        "swap_used": max(mem.get("SwapTotal", 0) - mem.get("SwapFree", 0), 0),
    }

    disks, seen = [], set()
    for line in s.get("df", [])[1:]:
        f = line.split(None, 6)
        if len(f) < 7 or not f[2].isdigit():
            continue
        device, fstype, size, used, free, mount = f[0], f[1], int(f[2]), int(f[3]), int(f[4]), f[6]
        # Inside a container the real disk is the overlay at "/"; other overlays are image layers,
        # and single files bound in from the host (/etc/hosts, /usr/bin/nvidia-smi) are not disks.
        if fstype == "overlay" and mount != "/":
            continue
        if size == 0 or device in seen or mount.startswith((
                "/boot", "/snap", "/run", "/var/lib/docker", "/var/lib/containers", "/var/lib/kubelet",
                "/etc/", "/usr/bin/", "/usr/lib/", "/usr/lib64/", "/usr/share/", "/dev/", "/proc/", "/sys/")):
            continue
        seen.add(device)
        disks.append({"mount": mount, "device": device, "fstype": fstype,
                      "total": size * 1024, "used": used * 1024,
                      "pct": round(100.0 * used / (used + free), 1) if used + free else 0.0})
    disks.sort(key=lambda d: -d["pct"])
    raw["disks"] = disks[:12]

    rx = tx = 0
    for line in s.get("net", [])[2:]:
        name, _, rest = line.partition(":")
        name, f = name.strip(), rest.split()
        if len(f) < 9 or name == "lo" or name.startswith(("veth", "docker", "br-", "virbr")):
            continue
        rx += int(f[0])
        tx += int(f[8])
    raw["net_rx"], raw["net_tx"] = rx, tx

    procs = []
    for line in s.get("procs", []):
        f = line.split(None, 4)
        if len(f) == 5:
            procs.append({"pid": f[0], "user": f[1], "cpu": _num(f[2]), "mem": _num(f[3]), "name": f[4]})
    raw["procs"] = procs

    # Programs on each card, summed per user: {card uuid: {user: [memory in MiB, programs]}}
    on_card = {}
    card_pids = {}      # card uuid -> the programs on it, with the programs that started them
    for line in s.get("gpu_apps", []):
        f = [x.strip() for x in line.split(",")]
        if len(f) in (4, 5):
            mine = on_card.setdefault(f[0], {}).setdefault(f[3], [0.0, 0])
            mine[0] += _num(f[2]) or 0
            mine[1] += 1
            card_pids.setdefault(f[0], set()).update([f[1]] + (f[4].split() if len(f) == 5 else []))
    apps_ok = _first(s.get("gpu_apps_rc", [])) == "0"
    card_index = {}     # card uuid -> its number
    gpus = []
    for line in s.get("gpu", []):
        f = [x.strip() for x in line.split(",")]
        if len(f) in (6, 7):
            owners = None                       # None: the lookup did not work this time
            if len(f) == 7:
                card_index[f[6]] = f[0]
            if len(f) == 7 and apps_ok:
                owners = [{"user": user, "mem": mem, "procs": n}
                          for user, (mem, n) in sorted(on_card.get(f[6], {}).items(), key=lambda kv: -kv[1][0])]
            gpus.append({"index": f[0], "name": f[1], "util": _num(f[2]), "mem_used": _num(f[3]),
                         "mem_total": _num(f[4]), "temp": _num(f[5]), "owners": owners})
    raw["gpus"] = gpus

    # Model servers: [{"port", "model", "gpus", "m": {counter name without the vllm: prefix: value}}]
    # "gpus" is the numbers of the cards the server's own programs sit on; None when the lookup
    # of programs per card did not work this time.
    servers, cur = [], None
    for line in s.get("llm", []):
        key, _, value = line.partition(" ")
        if key == "port":
            cur = {"port": _num(value, int), "model": "", "gpus": None, "m": {}}
            servers.append(cur)
        elif cur is not None and key == "model":
            cur["model"] = value.strip()
        elif cur is not None and key == "pids":
            if apps_ok:
                own = set(value.split())
                cur["gpus"] = [card_index[u] for u in card_index if own & card_pids.get(u, set())]
        elif cur is not None and key.startswith("vllm:") and _num(value) is not None:
            cur["m"][key[5:]] = _num(value)
    raw["llm"] = [x for x in servers if x["m"] and x["port"] is not None]

    # Scheduler: which one this host runs, and (on the rounds that asked) its answer.
    raw["sched_kind"] = _first(s.get("sched", [])) or "none"
    raw["sched_found"] = _first(s.get("sched_found", [])) or "none"
    raw["sched_error"] = _first(s.get("sched_error", []))
    raw["sched"] = None
    try:
        if "slurm_rc" in s:
            raw["sched"] = parse_slurm(s)
        elif "pbs_rc" in s:
            raw["sched"] = parse_pbs(s)
    except Exception as exc:   # an odd scheduler answer must not take the whole host down
        raw["sched_error"] = "Could not read the scheduler's answer (%s: %s)" % (type(exc).__name__, exc)
    return raw


# --------------------------------------------------------------- slurm -----

_MEM_UNITS = {"K": 1024, "M": 1024 ** 2, "G": 1024 ** 3, "T": 1024 ** 4}
_NODE_UP = ("IDLE", "MIXED", "ALLOCATED", "COMPLETING")
_NODE_OFF_FLAGS = {"DRAIN", "DOWN", "NOT_RESPONDING", "FAIL", "MAINT", "POWERED_DOWN",
                   "POWERING_DOWN", "REBOOT_ISSUED", "INVALID_REG", "FUTURE"}


def _dur(text):
    """Durations (MM:SS, H:MM:SS, D-HH:MM:SS) -> seconds; None for N/A, UNLIMITED."""
    days, _, rest = (text or "").strip().rpartition("-")
    try:
        secs = 0.0
        for part in rest.split(":"):
            secs = secs * 60 + float(part)
        return int(days or 0) * 86400 + secs
    except ValueError:
        return None


def _mem(text, bare_unit):
    text = (text or "").strip()
    if not text:
        return None
    unit = _MEM_UNITS.get(text[-1].upper())
    try:
        return int(float(text[:-1] if unit else text) * (unit or bare_unit))
    except ValueError:
        return None


def _gpu_request(text):
    """squeue's per-node request, e.g. 'gres/gpu:h100-96:1' -> ('h100-96', 1)."""
    for item in (text or "").split(","):
        item = item.strip()
        if item.startswith("gres/"):
            item = item[5:]
        parts = item.split(":")
        if parts[0] != "gpu":
            continue
        if len(parts) == 1:
            return None, 1
        if len(parts) == 2:
            return (None, int(parts[1])) if parts[1].isdigit() else (parts[1], 1)
        count = re.match(r"\d+", parts[2])
        return parts[1], int(count.group()) if count else 1
    return None, 0


def _gpu_tres(text):
    """'cpu=32,gres/gpu=2,gres/gpu:nv=2' -> {'nv': 2}; untyped nodes give {'gpu': n}."""
    typed, total = {}, 0
    for item in text.split(","):
        key, _, value = item.partition("=")
        if key == "gres/gpu" and value.isdigit():
            total = int(value)
        elif key.startswith("gres/gpu:") and value.isdigit():
            typed[key[9:]] = int(value)
    return typed or ({"gpu": total} if total else {})


def _clock(text):
    """'2026-12-17T21:23:37' -> seconds, for differences between two times from the same cluster."""
    try:
        return time.mktime(time.strptime(text, "%Y-%m-%dT%H:%M:%S"))
    except (ValueError, TypeError):
        return None


def _gpu_group(types, name):
    return types.setdefault(name, {"type": name, "total": 0, "used": 0, "free": 0,
                                   "offline": 0, "by_partition": {}})


def parse_slurm(s):
    if _first(s.get("slurm_rc", [])) != "0":
        return None   # squeue failed or timed out: keep showing the previous answer

    usage = {}        # live usage per job, summed over its running steps
    for line in s.get("slurm_sstat", []):
        step, _, tres = line.partition("|")
        u = usage.setdefault(step.split(".")[0], {"cpu": 0.0, "mem": 0})
        for item in tres.rstrip("|").split(","):
            key, _, value = item.partition("=")
            if key == "cpu":
                u["cpu"] += _dur(value) or 0
            elif key == "mem":
                u["mem"] += _mem(value, 1) or 0

    now = _clock(_first(s.get("slurm_now", [])))
    jobs = []
    for line in s.get("slurm_jobs", []):
        f = line.split("|", 14)
        if len(f) < 15:
            continue
        gpu_type, gpus = _gpu_request(f[9])
        u = usage.get(f[0])
        start, submit = _clock(f[12]), _clock(f[13])
        running = f[3] == "RUNNING"
        waited = starts_in = None
        if submit is not None:
            waited = (start if running else now)
            waited = max(waited - submit, 0) if waited is not None else None
        if not running and start is not None and now is not None:
            starts_in = max(start - now, 0)
        jobs.append({
            "waited": waited, "starts_in": starts_in,
            "raw_id": f[0], "id": f[1], "partition": f[2], "state": f[3],
            "elapsed": _dur(f[4]), "limit": _dur(f[5]), "left": _dur(f[6]),
            "node": f[7], "reason": f[8] if f[8] != "None" else "",
            "gpu_type": gpu_type, "gpus": gpus, "cpus": _num(f[10], int),
            "mem_req": _mem(f[11], 1024 ** 2), "start": f[12] if f[12] != "N/A" else "",
            "name": f[14], "cpu_secs": u["cpu"] if u else None,
            "mem_used": u["mem"] if u else None, "cpu_busy": None,
        })
    jobs.sort(key=lambda j: (j["state"] != "RUNNING", j["raw_id"]))

    done = []
    for line in s.get("slurm_done", []):
        f = line.split("|", 5)
        state = f[1].split(" ")[0] if len(f) > 1 else ""
        if len(f) < 6 or state in ("RUNNING", "PENDING", "") or f[4] in ("Unknown", ""):
            continue
        done.append({"id": f[0], "state": state, "elapsed": _dur(f[2]),
                     "exit": f[3], "end": f[4], "name": f[5]})
    done.sort(key=lambda j: j["end"], reverse=True)

    types, partitions = {}, []
    for line in s.get("slurm_nodes", []):
        kv = dict(tok.partition("=")[::2] for tok in line.split())
        cfg, alloc = _gpu_tres(kv.get("CfgTRES", "")), _gpu_tres(kv.get("AllocTRES", ""))
        if list(alloc) == ["gpu"] and "gpu" not in cfg and len(cfg) == 1:
            alloc = {next(iter(cfg)): alloc["gpu"]}
        state = kv.get("State", "").replace("*", "").split("+")
        up = state[0] in _NODE_UP and not set(state[1:]) & _NODE_OFF_FLAGS
        for gpu_type, total in cfg.items():
            used = min(alloc.get(gpu_type, 0), total)
            g = _gpu_group(types, gpu_type)
            g["total"] += total
            g["used"] += used
            if not up:
                g["offline"] += total - used
                continue
            g["free"] += total - used
            for part in kv.get("Partitions", "").split(","):
                if part:
                    g["by_partition"][part] = g["by_partition"].get(part, 0) + total - used
                    if part not in partitions:
                        partitions.append(part)

    gpu_checks, job_mem = None, {}
    if "slurm_gpu" in s:
        gpu_checks, cards, mem = {}, None, None
        for line in s["slurm_gpu"]:
            if line.startswith("job "):
                cards = gpu_checks.setdefault(line[4:].strip(), {})
                mem = job_mem.setdefault(line[4:].strip(), {})
                continue
            if line.startswith("mem "):      # the job's own memory accounting: anon / file / shmem, in bytes
                part = line.split()
                if mem is not None and len(part) == 3 and part[2].isdigit():
                    mem[part[1]] = int(part[2])
                continue
            f = [x.strip() for x in line.split(",")]
            if cards is None or len(f) != 6:
                continue
            c = cards.setdefault(f[0], {"index": f[0], "name": f[1], "utils": [], "mem_used": None,
                                        "mem_total": _num(f[4]), "temp": _num(f[5])})
            if _num(f[2]) is not None:
                c["utils"].append(_num(f[2]))
            if _num(f[3]) is not None:
                c["mem_used"] = max(c["mem_used"] or 0, _num(f[3]))
        for job_id, cards in gpu_checks.items():
            out = []
            for c in cards.values():
                utils = c.pop("utils")
                c["util_avg"] = round(sum(utils) / len(utils), 1) if utils else None
                c["util_max"] = max(utils) if utils else None
                out.append(c)
            gpu_checks[job_id] = out      # an empty list means the reading failed

    waits = None
    if "slurm_wait" in s:
        waits = {}
        for line in s["slurm_wait"]:
            f = line.split("|", 3)
            if len(f) < 4:
                continue
            found = re.search(r"to start at (\S+)", f[3])
            start = _clock(found.group(1)) if found else None
            ok = start is not None and now is not None
            reason = re.sub(r"^sbatch: (error: )?", "", f[3]).strip()[:200]
            waits.setdefault("gpu" if f[1] == "*" else f[1], {})[f[0]] = {
                "wait": max(start - now, 0) if ok else None, "start": found.group(1) if ok else "",
                "limit": _dur(f[2]), "error": None if ok else reason or "Slurm gave no answer"}

    history = None
    if "slurm_hist" in s:
        seen = {}
        for line in s["slurm_hist"]:
            f = line.split("|")
            if len(f) < 4:
                continue
            submit, start = _clock(f[2]), _clock(f[3])
            card = re.search(r"gres/gpu:([^=,]+)=", f[1])
            if submit is None or start is None or not ("gres/gpu" in f[1]):
                continue
            seen.setdefault(card.group(1) if card else "gpu", {}).setdefault(f[0], []).append(max(start - submit, 0))
        history = {card: {part: {"n": len(v), "median": statistics.median(v), "max": max(v)}
                          for part, v in parts.items()} for card, parts in seen.items()}

    return {"kind": "slurm", "user": _first(s.get("slurm_user", [])), "jobs": jobs, "done": done[:6],
            "gpu_checks": gpu_checks, "job_mem": job_mem, "waits": waits, "wait_history": history, "gpu_types": sorted(types.values(), key=lambda g: g["type"]),
            "partitions": partitions}


# ----------------------------------------------------------------- pbs -----
# PBS Professional / OpenPBS, read through `qstat -f -F json` and `pbsnodes -a`.

_PBS_STATES = {"R": "RUNNING", "B": "RUNNING", "E": "COMPLETING", "Q": "PENDING", "W": "PENDING",
               "T": "PENDING", "H": "HELD", "S": "SUSPENDED", "U": "SUSPENDED", "M": "MOVED"}
_PBS_NODE_UP = {"free", "job-busy", "job-exclusive", "resv-exclusive", "busy"}
_PBS_UNITS = {"": 1, "k": 1024, "m": 1024 ** 2, "g": 1024 ** 3, "t": 1024 ** 4, "p": 1024 ** 5}


def _pbs_json(lines):
    text = "\n".join(lines).strip()
    if not text:
        return {}
    try:
        return json.loads(text)
    except ValueError:
        return json.loads(text, strict=False)   # some versions leave control characters unescaped


def _pbs_mem(text):
    match = re.match(r"^(\d+(?:\.\d+)?)\s*([kmgtp]?)b?$", str(text or "").strip().lower())
    return int(float(match.group(1)) * _PBS_UNITS[match.group(2)]) if match else None


def _pbs_time(value):
    """'Thu Dec 17 16:10:00 2026' or an epoch -> '2026-12-17T16:10:00' (the cluster's local time)."""
    if value in (None, ""):
        return ""
    try:
        if str(value).isdigit():
            return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(int(value)))
        return time.strftime("%Y-%m-%dT%H:%M:%S", time.strptime(str(value).strip(), "%a %b %d %H:%M:%S %Y"))
    except (ValueError, OverflowError):
        return ""


def _pbs_job(job_id, j):
    used = j.get("resources_used") if isinstance(j.get("resources_used"), dict) else {}
    req = j.get("Resource_List") if isinstance(j.get("Resource_List"), dict) else {}
    code = str(j.get("job_state", ""))
    state = _PBS_STATES.get(code, code or "UNKNOWN")
    elapsed, limit = _dur(str(used.get("walltime", ""))), _dur(str(req.get("walltime", "")))
    hosts = []
    for chunk in str(j.get("exec_host", "")).split("+"):
        host = chunk.split("/")[0]
        if host and host not in hosts:
            hosts.append(host)
    busy = _num(used.get("cpupercent"))
    estimated = j.get("estimated") if isinstance(j.get("estimated"), dict) else {}
    return {
        "raw_id": job_id, "id": job_id.split(".")[0], "partition": str(j.get("queue", "")), "state": state,
        "elapsed": elapsed or 0, "limit": limit,
        "left": max(limit - (elapsed or 0), 0) if limit is not None else None,
        "node": (hosts[0] + (" +%d" % (len(hosts) - 1) if len(hosts) > 1 else "")) if hosts else "",
        "reason": "" if state == "RUNNING" else str(j.get("comment", "")),
        "gpu_type": None, "gpus": _num(req.get("ngpus"), int) or 0, "cpus": _num(req.get("ncpus"), int),
        "mem_req": _pbs_mem(req.get("mem")), "start": _pbs_time(estimated.get("start_time")),
        "name": str(j.get("Job_Name", "")), "cpu_secs": None, "mem_used": _pbs_mem(used.get("mem")),
        "cpu_busy": round(busy / 100.0, 2) if busy is not None and state == "RUNNING" else None,
    }


def parse_pbs(s):
    if _first(s.get("pbs_rc", [])) != "0":
        return None   # qselect failed or timed out: keep showing the previous answer

    jobs = [_pbs_job(job_id, j) for job_id, j in (_pbs_json(s.get("pbs_jobs", [])).get("Jobs") or {}).items()]
    jobs.sort(key=lambda j: (j["state"] != "RUNNING", j["raw_id"]))

    done = []
    for job_id, j in (_pbs_json(s.get("pbs_done", [])).get("Jobs") or {}).items():
        used = j.get("resources_used") if isinstance(j.get("resources_used"), dict) else {}
        code = _num(j.get("Exit_status"), int)
        done.append({"id": job_id.split(".")[0], "state": "COMPLETED" if code == 0 else "FAILED",
                     "elapsed": _dur(str(used.get("walltime", ""))), "exit": "" if code is None else str(code),
                     "end": _pbs_time(j.get("obittime") or j.get("mtime")), "name": str(j.get("Job_Name", ""))})
    done.sort(key=lambda j: j["end"], reverse=True)

    types = {}
    for line in s.get("pbs_nodes", []):
        f = line.split("|")
        if len(f) != 5:
            continue
        total, used = _num(f[2], int) or 0, _num(f[3], int) or 0
        used = min(used, total)
        g = _gpu_group(types, f[4] or "GPU")
        g["total"] += total
        g["used"] += used
        up = bool(f[1]) and set(f[1].split(",")) <= _PBS_NODE_UP
        g["free" if up else "offline"] += total - used

    return {"kind": "pbs", "user": _first(s.get("pbs_user", [])), "jobs": jobs, "done": done[:6],
            "gpu_checks": None, "gpu_types": sorted(types.values(), key=lambda g: g["type"]),
            "partitions": []}


# ------------------------------------------------------- ssh monitors ------

class HostMonitor:
    kind = "ssh"

    def __init__(self, name, template, target, opts):
        self.name, self.template, self.target, self.opts = name, template, target, opts
        self.interval = opts["interval"]
        self.lock = threading.Lock()
        self.stopped = threading.Event()
        self.wake = threading.Event()
        self.history = deque(maxlen=HISTORY_POINTS)
        self.latest = None
        self.status = "connecting"
        self.error = None
        self.last_ok = None
        self.next_poll = None
        self.fails = 0
        self._prev = None
        self.fallback = opts["fallback_target"] if opts["fallback_target"] != target else ""
        self.route = "direct"          # or "fallback": which SSH alias answered last
        self._direct_tried = 0.0
        self._login_needed = None      # the fallback refused us (it wants a manual login): its message
        self._try_fallback_anyway = False
        self._owners = {}              # card index -> (when, owners) from the last lookup that worked
        self._llm = {}                 # port -> {"prev": last counters, "hist": recent rates}
        self.sched = None
        self._sched_at = 0.0
        self._job_cpu = {}
        self._gpu_at = 0.0
        self._gpu_checks = {}          # job id -> {"t": when, "cards": [...]}
        self.force_gpu = False
        self._wait_at = 0.0
        self._waits = None             # {"t": when, "items": {card type: {partition: {...}}}, "history": ...}
        self._wait_skip = set()        # partitions that turned this account away; not asked again
        threading.Thread(target=self._run, daemon=True, name="poll-" + name).start()

    def _run(self):
        warm = False
        while not self.stopped.is_set():
            try:
                now = time.time()
                want_sched = want_gpu = want_wait = False
                if self.opts["scheduler"] != "none":
                    want_gpu = self._gpu_check_due(now)
                    want_wait = self._wait_due(now)
                    want_sched = want_gpu or want_wait or now - self._sched_at >= self.opts["scheduler_every"]
                if want_wait:
                    self._wait_at = now
                if want_sched:
                    self._sched_at = now
                if want_gpu:
                    self._gpu_at = now
                    self.force_gpu = False
                raw = self._read(want_sched, want_gpu, want_wait)
                self._ingest(raw, time.time())
                # The second sample comes quickly so rates (CPU %, network) appear at once.
                delay = self.interval if warm else 1.0
                warm = True
            except CollectError as exc:
                with self.lock:
                    self.fails += 1
                    self.status = "down"
                    self.error = str(exc)
                    self._prev = None
                    # Back off, so a host that rejects us is not hammered with logins.
                    delay = min(self.interval * 2 ** min(self.fails, 8), MAX_BACKOFF)
                warm = False
            except Exception as exc:  # a parsing surprise should not kill the poller
                with self.lock:
                    self.fails += 1
                    self.status = "down"
                    self.error = "Could not read the server's answer: %s" % exc
                    self._prev = None
                    delay = MAX_BACKOFF
                warm = False
            with self.lock:
                self.next_poll = time.time() + delay
            self.wake.wait(delay)
            self.wake.clear()

    def _read(self, *wants):
        """Read the server by whichever route works: the target itself, or the fallback alias
        (typically the same host through a jump host) when the target does not answer.
        While on the fallback, the direct route is tried again every direct_retry_every seconds."""
        skip = sorted(self._wait_skip)
        if not self.fallback:
            return collect(self.target, self.opts, *wants, skip)
        now = time.time()
        check_direct = self.route == "direct" or now - self._direct_tried >= self.opts["direct_retry_every"]
        direct_error = None
        if check_direct:
            self._direct_tried = now
            try:
                # A quick look is enough when it is only a check for being back on the network.
                raw = collect(self.target, self.opts, *wants, skip, connect_timeout=10 if self.route == "direct" else 5)
                self.route = "direct"
                return raw
            except CollectError as exc:
                direct_error = str(exc)
                drop_shared_connection(self.target)
        # A fallback that refused us for lack of a login (a jump host that also wants a password)
        # is not asked again on every retry: repeated failed logins can get an account locked.
        # It is tried again once a shared connection to it is open, or when Retry is pressed.
        if self._login_needed and not self._try_fallback_anyway and not shared_connection_open(self.fallback):
            fallback_error = self._login_needed
        else:
            self._try_fallback_anyway = False
            try:
                raw = collect(self.fallback, self.opts, *wants, skip)
                self.route, self._login_needed = "fallback", None
                return raw
            except CollectError as exc:
                fallback_error = str(exc).split(" (key not accepted")[0]
                if _NEEDS_LOGIN.search(fallback_error):
                    fallback_error += (
                        ". This route needs you to log in once: run \"ssh -fN %s\" in a terminal and enter the "
                        "password. The monitor then uses that connection and will not try to log in by itself."
                        % self.fallback)
                    self._login_needed = fallback_error
        if direct_error is None:        # the fallback just stopped working: is the direct route back?
            self._direct_tried = now
            try:
                raw = collect(self.target, self.opts, *wants, skip, connect_timeout=5)
                self.route = "direct"
                return raw
            except CollectError as exc:
                direct_error = str(exc)
        raise CollectError("Direct route (%s): %s  |  Fallback route (%s): %s"
                           % (self.target, direct_error.split(" (key not accepted")[0], self.fallback, fallback_error))

    def _ingest(self, raw, now):
        prev = self._prev
        cpu = rx_rate = tx_rate = None
        if prev:
            dt = now - prev["t"]
            d_total = raw["cpu_total"] - prev["cpu_total"]
            d_idle = raw["cpu_idle"] - prev["cpu_idle"]
            if d_total > 0:
                cpu = round(max(0.0, min(100.0, 100.0 * (d_total - d_idle) / d_total)), 1)
            d_rx, d_tx = raw["net_rx"] - prev["net_rx"], raw["net_tx"] - prev["net_tx"]
            if dt > 0 and d_rx >= 0 and d_tx >= 0:   # negative means the counters reset
                rx_rate, tx_rate = round(d_rx / dt), round(d_tx / dt)
        self._prev = {"t": now, "cpu_total": raw["cpu_total"], "cpu_idle": raw["cpu_idle"],
                      "net_rx": raw["net_rx"], "net_tx": raw["net_tx"]}
        # Card owners: when a lookup fails (it can time out on a busy machine), keep showing the
        # last answer for a while, marked with its age, instead of dropping the names.
        for g in raw["gpus"]:
            if g["owners"] is not None:
                self._owners[g["index"]] = (now, g["owners"])
                g["owners_age"] = 0
            else:
                when, last = self._owners.get(g["index"], (0, None))
                if last is not None and now - when <= 900:
                    g["owners"], g["owners_age"] = last, round(now - when)
        mem = raw["mem"]
        mem_pct = round(100.0 * mem["used"] / mem["total"], 1) if mem["total"] else None
        snapshot = {k: raw[k] for k in ("hostname", "os", "kernel", "uptime", "load", "ncpu",
                                        "users", "mem", "disks", "procs", "gpus")}
        snapshot.update({"t": now, "cpu": cpu, "mem_pct": mem_pct, "rx": rx_rate, "tx": tx_rate})
        snapshot["llm"] = self._model_servers(raw, now)
        # A scheduler is installed here but this server's template does not use it.
        snapshot["sched_unused"] = raw["sched_found"] if raw["sched_kind"] == "none" and raw["sched_found"] != "none" else None
        sched = self._scheduler(raw, now)
        snapshot["sched"] = sched
        with self.lock:
            self.sched = sched
            self.latest = snapshot
            self.status = "up"
            self.error = None
            self.fails = 0
            self.last_ok = now
            self.history.append({"t": round(now, 1), "cpu": cpu, "mem": mem_pct,
                                 "load": raw["load"][0] if raw["load"] else None,
                                 "rx": rx_rate, "tx": tx_rate})

    def _model_servers(self, raw, now):
        """Turn each vLLM server's running totals into rates since the previous reading:
        tokens generated per second over all requests, and the speed of a single request."""
        out = []
        for srv in raw["llm"]:
            m, port = srv["m"], srv["port"]
            itl = "inter_token_latency_seconds" if "inter_token_latency_seconds_count" in m else "time_per_output_token_seconds"
            now_vals = {"t": now, "gen": m.get("generation_tokens_total"), "prompt": m.get("prompt_tokens_total"),
                        "itl_sum": m.get(itl + "_sum"), "itl_n": m.get(itl + "_count"),
                        "ttft_sum": m.get("time_to_first_token_seconds_sum"), "ttft_n": m.get("time_to_first_token_seconds_count")}
            state = self._llm.setdefault(port, {"prev": None, "hist": deque(maxlen=HISTORY_POINTS), "gpus": None})
            prev, state["prev"] = state["prev"], now_vals
            # A server stays on its cards for as long as it runs: a lookup that failed, or that
            # came back empty for a moment, does not take the answer away.
            if srv["gpus"]:
                state["gpus"] = srv["gpus"]

            def gained(key):
                if not prev or now_vals[key] is None or prev[key] is None:
                    return None
                return now_vals[key] - prev[key]

            gen_rate = prompt_rate = per_request = first_token = None
            dt = now - prev["t"] if prev else 0
            if dt > 0 and gained("gen") is not None and gained("gen") >= 0:     # a drop means the server restarted
                gen_rate = round(gained("gen") / dt, 1)
                if gained("prompt") is not None and gained("prompt") >= 0:
                    prompt_rate = round(gained("prompt") / dt, 1)
                # Tokens of one request arrive this far apart on average: its own speed.
                if gained("itl_sum") and gained("itl_n") and gained("itl_sum") > 0 and gained("itl_n") > 0:
                    per_request = round(gained("itl_n") / gained("itl_sum"), 1)
                if gained("ttft_n") and gained("ttft_n") > 0 and gained("ttft_sum") is not None:
                    first_token = round(gained("ttft_sum") / gained("ttft_n"), 2)
            state["hist"].append({"t": round(now, 1), "gen": gen_rate, "per": per_request})
            asked, hit = m.get("prefix_cache_queries_total"), m.get("prefix_cache_hits_total")
            kv = m.get("kv_cache_usage_perc", m.get("gpu_cache_usage_perc"))
            out.append({"port": port, "model": srv["model"], "gpus": state["gpus"] or [], "gen_rate": gen_rate, "prompt_rate": prompt_rate,
                        "per_request": per_request, "first_token": first_token,
                        "running": m.get("num_requests_running"), "waiting": m.get("num_requests_waiting"),
                        "finished": m.get("request_success_total"),
                        "kv_pct": round(100 * kv, 1) if kv is not None else None,
                        "hit_pct": round(100 * hit / asked, 1) if asked and hit is not None else None,
                        "gen_total": now_vals["gen"], "prompt_total": now_vals["prompt"],
                        "history": list(state["hist"])})
        live = {srv["port"] for srv in raw["llm"]}
        self._llm = {port: st for port, st in self._llm.items() if port in live}
        return out

    def _gpu_check_due(self, now):
        """Slurm only. On schedule, on request, and once straight away for a GPU job not read yet."""
        every = self.opts["gpu_check_every"]
        sched = self.sched
        if sched is None:
            return bool(every) and self._gpu_at == 0.0     # first contact: read along with the first query
        if sched.get("kind") != "slurm" or sched.get("error"):
            return False
        if self.force_gpu:
            return True
        if not every:
            return False
        if now - self._gpu_at >= every:
            return True
        unseen = [j for j in sched["jobs"][:GPU_CHECK_JOBS]
                  if j["state"] == "RUNNING" and j["gpus"] and j["raw_id"] not in self._gpu_checks]
        return bool(unseen) and now - self._gpu_at >= 120

    def _wait_due(self, now):
        """Slurm only: time for another round of "when would a new job start?" dry runs."""
        every = self.opts["queue_estimate_every"]
        if not every:
            return False
        sched = self.sched
        if sched is None:
            return self._wait_at == 0.0
        return sched.get("kind") == "slurm" and not sched.get("error") and now - self._wait_at >= every

    def _scheduler(self, raw, now):
        kind = raw["sched_kind"]
        if kind == "none":
            return None
        if raw["sched_error"]:
            return {"kind": kind, "error": raw["sched_error"], "t": now, "user": "", "jobs": [],
                    "done": [], "gpu_types": [], "partitions": [], "gpu_next": None}
        fresh = raw["sched"]
        if fresh is None:
            return self.sched          # not asked this round, or the scheduler did not answer
        waits, history = fresh.pop("waits", None), fresh.pop("wait_history", None)
        if waits is not None:
            # A partition where every dry run was refused for who we are (not for lack of
            # resources) is one this account cannot use: drop it and stop asking.
            refused = {}
            for cells in waits.values():
                for part, cell in cells.items():
                    no = bool(cell["error"]) and bool(re.search(
                        r"invalid (qos|account|partition)|access denied|not permitted", cell["error"], re.I))
                    refused[part] = refused.get(part, True) and no
            self._wait_skip |= {part for part, all_no in refused.items() if all_no}
            waits = {card: {p: c for p, c in cells.items() if p not in self._wait_skip} for card, cells in waits.items()}
            self._waits = {"t": now, "items": {k: v for k, v in waits.items() if v}, "history": history or {},
                           "days": self.opts["queue_history_days"], "cpus": self.opts["queue_estimate_cpus"],
                           "mem_gb": self.opts["queue_estimate_mem_gb"]}
        fresh["waits"] = self._waits if kind == "slurm" else None
        checks, job_mem = fresh.pop("gpu_checks"), fresh.pop("job_mem", {})
        if checks is not None:
            for job_id, cards in checks.items():
                self._gpu_checks[job_id] = {"t": now, "cards": cards, "mem": job_mem.get(job_id) or None}
        running = {j["raw_id"] for j in fresh["jobs"]}
        self._gpu_checks = {k: v for k, v in self._gpu_checks.items() if k in running}
        for job in fresh["jobs"]:
            job["gpu_check"] = self._gpu_checks.get(job["raw_id"])
        every = self.opts["gpu_check_every"]
        fresh["gpu_next"] = self._gpu_at + every if every and kind == "slurm" else None
        # Slurm: how many cores a job is using right now is the CPU time it gained over the
        # last few samples. Averaged, because Slurm only refreshes these numbers every ~30 s.
        # (PBS reports the figure itself, so cpu_secs is empty there.)
        for job in fresh["jobs"]:
            cpu = job.pop("cpu_secs")
            if cpu is None:
                continue
            samples = self._job_cpu.setdefault(job["raw_id"], deque(maxlen=3))
            if samples and cpu < samples[-1][1]:
                samples.clear()        # a job step ended and took its CPU time with it
            samples.append((now, cpu))
            span = samples[-1][0] - samples[0][0]
            if span >= 20:
                job["cpu_busy"] = round((samples[-1][1] - samples[0][1]) / span, 2)
        self._job_cpu = {k: v for k, v in self._job_cpu.items() if k in running}
        fresh["t"] = now
        return fresh

    def state(self):
        with self.lock:
            return {"name": self.name, "kind": "ssh", "target": self.target,
                    "route": self.route, "fallback": self.fallback,
                    "template": self.template["id"], "template_label": self.template["label"],
                    "options": self.opts, "status": self.status, "error": self.error,
                    "last_ok": self.last_ok, "next_poll": self.next_poll,
                    "latest": self.latest, "history": list(self.history)}

    def retry(self):
        self._try_fallback_anyway = True     # an explicit Retry may try the fallback's login once more
        self.wake.set()

    def check_gpus(self):
        self.force_gpu = True
        self.wake.set()

    def stop(self):
        self.stopped.set()
        self.wake.set()


# ---------------------------------------------------- website monitors -----

USER_AGENT = "ServerMonitor/1.0"


def fetch(url, timeout, limit=3000000):
    """GET one page. Returns (result, body, headers); result['status'] is None when nothing answered."""
    res = {"url": url, "status": None, "ms": None, "bytes": None, "error": None}
    body, headers = b"", {}
    started = time.time()
    try:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read(limit)
            res["status"], headers = resp.status, resp.headers
    except urllib.error.HTTPError as exc:
        res["status"], headers = exc.code, exc.headers
    except urllib.error.URLError as exc:
        reason = exc.reason
        res["error"] = "No answer within %d s" % timeout if isinstance(reason, socket.timeout) else str(reason)
    except socket.timeout:
        res["error"] = "No answer within %d s" % timeout
    except (OSError, ValueError, http.client.HTTPException) as exc:
        res["error"] = str(exc) or type(exc).__name__
    if res["status"] is not None:
        res["ms"] = round((time.time() - started) * 1000)
        res["bytes"] = len(body)
    return res, body, headers


def cert_info(host, port, timeout):
    try:
        ctx = ssl.create_default_context()
        with socket.create_connection((host, port), timeout=timeout) as sock:
            with ctx.wrap_socket(sock, server_hostname=host) as tls:
                cert = tls.getpeercert()
        issuer = dict(pair[0] for pair in cert.get("issuer", ()))
        return {"expires": ssl.cert_time_to_seconds(cert["notAfter"]),
                "issuer": issuer.get("organizationName", ""), "error": None}
    except Exception as exc:
        return {"expires": None, "issuer": "", "error": str(exc) or type(exc).__name__}


def find_feed(html, base):
    for tag in re.findall(r"<link\b[^>]*>", html, re.I):
        if re.search(r"application/(rss|atom)\+xml", tag, re.I):
            href = re.search(r"""href\s*=\s*["']([^"']+)""", tag, re.I)
            if href:
                return urljoin(base, unescape(href.group(1)))
    return None


def find_generator(html):
    for pattern in (r"""<meta[^>]+name\s*=\s*["']generator["'][^>]*content\s*=\s*["']([^"']+)""",
                    r"""<meta[^>]+content\s*=\s*["']([^"']+)["'][^>]*name\s*=\s*["']generator["']"""):
        match = re.search(pattern, html, re.I)
        if match:
            return unescape(match.group(1))[:60]
    return ""


def _feed_date(text):
    try:
        return parsedate_to_datetime(text).timestamp()
    except (TypeError, ValueError, IndexError):
        pass
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def read_feed(body):
    """Newest entry of an RSS or Atom feed: {'count', 'latest' (epoch), 'title'}."""
    if b"<!doctype" in body[:4096].lower() or b"<!entity" in body.lower():
        raise ValueError("the feed declares a DTD, which is not read")
    latest, title, count = None, "", 0
    for el in ET.fromstring(body).iter():
        if not isinstance(el.tag, str) or el.tag.rsplit("}", 1)[-1] not in ("item", "entry"):
            continue
        count += 1
        fields = {child.tag.rsplit("}", 1)[-1]: (child.text or "").strip()
                  for child in el if isinstance(child.tag, str)}
        stamp = fields.get("pubDate") or fields.get("published") or fields.get("date") or fields.get("updated")
        when = _feed_date(stamp) if stamp else None
        if when and (latest is None or when > latest):
            latest, title = when, fields.get("title", "")
    return {"count": count, "latest": latest, "title": title[:140]}


class WebMonitor:
    kind = "http"

    def __init__(self, name, template, target, opts):
        self.name, self.template, self.target, self.opts = name, template, target, opts
        self.interval = opts["interval"]
        self.lock = threading.Lock()
        self.stopped = threading.Event()
        self.wake = threading.Event()
        self.history = deque(maxlen=HISTORY_POINTS)
        self.latest = None
        self.status = "connecting"
        self.error = None
        self.last_ok = None
        self.next_poll = None
        self._cert, self._cert_at = None, 0.0
        self._feed, self._feed_at = None, 0.0
        threading.Thread(target=self._run, daemon=True, name="web-" + name).start()

    def _run(self):
        while not self.stopped.is_set():
            try:
                self._poll()
            except Exception as exc:   # one odd answer must not end the checks
                with self.lock:
                    self.status, self.error = "down", "Check failed: %s" % exc
            with self.lock:
                self.next_poll = time.time() + self.interval
            self.wake.wait(self.interval)
            self.wake.clear()

    def _poll(self):
        o, now = self.opts, time.time()
        checks, home_html = [], ""
        for i, path in enumerate(o["paths"]):
            url = self.target if path == "/" else self.target.rstrip("/") + path
            res, body, headers = fetch(url, o["timeout"])
            ok = res["status"] == o["expect_status"]
            if res["status"] is not None and not ok:
                res["error"] = "Answered %s, expected %s" % (res["status"], o["expect_status"])
            if i == 0:
                home_html = body.decode("utf-8", "replace") if ok else ""
                server_header = headers.get("Server", "") if headers else ""
                if ok and o["expect_text"] and o["expect_text"] not in home_html:
                    ok, res["error"] = False, "The page loaded, but the expected text is not on it"
            res.update(path=path, ok=ok, slow=bool(res["ms"] and res["ms"] > o["slow_ms"]))
            checks.append(res)

        parsed = urlparse(self.target)
        if parsed.scheme == "https" and now - self._cert_at >= 3600:
            self._cert, self._cert_at = cert_info(parsed.hostname, parsed.port or 443, o["timeout"]), now
        cert = None
        if self._cert:
            cert = dict(self._cert)
            cert["days_left"] = None if cert["expires"] is None else int((cert["expires"] - now) // 86400)

        if o["feed"] and checks[0]["ok"] and now - self._feed_at >= 600:
            self._feed_at = now
            url = find_feed(home_html, self.target) if o["feed"] == "auto" else self.target.rstrip("/") + o["feed"]
            if not url:
                self._feed = None if o["feed"] == "auto" else {"url": "", "error": "No feed found"}
            else:
                res, body, _ = fetch(url, o["timeout"])
                try:
                    if res["status"] != 200:
                        raise ValueError(res["error"] or "answered %s" % res["status"])
                    self._feed = dict(read_feed(body), url=url, error=None)
                except (ValueError, ET.ParseError) as exc:
                    self._feed = {"url": url, "error": "Could not read the feed: %s" % exc}

        home = checks[0]
        with self.lock:
            self.history.append({"t": round(now, 1), "ms": home["ms"], "ok": home["ok"]})
            good = sum(1 for p in self.history if p["ok"])
            self.latest = {"t": now, "url": self.target, "checks": checks, "cert": cert, "feed": self._feed,
                           "server": server_header, "generator": find_generator(home_html),
                           "uptime_pct": round(100.0 * good / len(self.history), 1),
                           "since": self.history[0]["t"]}
            self.status = "up" if home["ok"] else "down"
            self.error = None if home["ok"] else home["error"]
            if home["ok"]:
                self.last_ok = now

    def state(self):
        with self.lock:
            return {"name": self.name, "kind": "http", "target": self.target,
                    "template": self.template["id"], "template_label": self.template["label"],
                    "options": self.opts, "status": self.status, "error": self.error,
                    "last_ok": self.last_ok, "next_poll": self.next_poll,
                    "latest": self.latest, "history": list(self.history)}

    def retry(self):
        self.wake.set()

    def stop(self):
        self.stopped.set()
        self.wake.set()


class BrokenEntry:
    """A config.json entry that could not be started. Shown with its reason, and kept
    in the file untouched so fixing the template or the entry brings it back."""
    kind = "broken"

    def __init__(self, entry, reason):
        self.name = str(entry.get("name", "?"))
        self.entry, self.reason = entry, reason

    def state(self):
        return {"name": self.name, "kind": "broken", "target": str(self.entry.get("target", "")),
                "template": str(self.entry.get("template", "")), "template_label": "", "options": {},
                "status": "down", "error": self.reason, "last_ok": None, "next_poll": None,
                "latest": None, "history": []}

    def retry(self):
        pass

    def stop(self):
        pass


# ------------------------------------------------------------ registry -----

def normalise_target(kind, target):
    """Returns the cleaned target, or raises ValueError with a message for the user."""
    target = str(target or "").strip()
    if kind == "ssh":
        if not HOST_RE.match(target) or len(target) > 255:
            raise ValueError("Enter an SSH host alias, a hostname, or user@hostname.")
        return target
    if "://" not in target:
        target = "https://" + target
    parsed = urlparse(target)
    if parsed.scheme not in ("http", "https") or not parsed.hostname or len(target) > 500:
        raise ValueError("Enter a web address such as https://example.com.")
    return target


def build_monitor(entry, templates, overrides=None):
    name = entry.get("name")
    if not isinstance(name, str) or not NAME_RE.match(name):
        raise ValueError("The name may use letters, digits and . _ @ - only.")
    tpl = templates.get(entry.get("template"))
    if tpl is None:
        raise ValueError("Template \"%s\" was not found in the templates folder." % entry.get("template"))
    if tpl["error"]:
        raise ValueError(tpl["error"])
    target = normalise_target(tpl["kind"], entry.get("target"))
    opts = resolve_options(tpl["kind"], tpl["options"], entry.get("options"), overrides)
    return (HostMonitor if tpl["kind"] == "ssh" else WebMonitor)(name, tpl, target, opts)


class Registry:
    def __init__(self, config_path, overrides=None):
        self.config_path = config_path
        self.overrides = overrides or {}
        self.lock = threading.Lock()
        self.monitors = {}      # name -> monitor, in display order
        self.entries = {}       # name -> the entry exactly as it is saved
        try:
            saved = json.loads(config_path.read_text())
        except (OSError, ValueError):
            saved = {}
        entries = saved.get("servers") if isinstance(saved, dict) else None
        if entries is None and isinstance(saved, dict):
            # Files written before templates existed: a bare list of SSH hosts.
            entries = [{"name": h, "template": "ssh", "target": h, "options": {"scheduler": "auto"}}
                       for h in saved.get("hosts", []) if isinstance(h, str)]
        templates = load_templates()
        for entry in entries or []:
            if isinstance(entry, dict) and isinstance(entry.get("name"), str) and entry["name"] not in self.entries:
                self._start(entry, templates)

    def _start(self, entry, templates):
        try:
            monitor = build_monitor(entry, templates, self.overrides)
        except ValueError as exc:
            monitor = BrokenEntry(entry, str(exc))
        self.entries[entry["name"]] = entry
        self.monitors[entry["name"]] = monitor

    def _save(self):
        data = {"servers": list(self.entries.values())}
        self.config_path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")

    def add(self, template, target, name=None):
        """Raises ValueError with a message for the user when the entry cannot be added."""
        templates = load_templates()
        tpl = templates.get(template)
        if tpl is None or tpl["error"]:
            raise ValueError(tpl["error"] if tpl else "Choose a template.")
        target = normalise_target(tpl["kind"], target)
        given = bool(name)
        if not given:
            name = target if tpl["kind"] == "ssh" else (urlparse(target).hostname or "site")
        entry = {"name": str(name).strip(), "template": template, "target": target}
        with self.lock:
            if entry["name"] in self.entries:
                same = self.entries[entry["name"]]
                if given or (same.get("template"), same.get("target")) == (template, target):
                    raise ValueError("\"%s\" is already being monitored." % entry["name"])
                # Same host under another template (or another site on the same domain): number it.
                base, n = entry["name"], 2
                while "%s-%d" % (base, n) in self.entries:
                    n += 1
                entry["name"] = "%s-%d" % (base, n)
            monitor = build_monitor(entry, templates, self.overrides)
            self.entries[entry["name"]] = entry
            self.monitors[entry["name"]] = monitor
            self._save()

    def change_template(self, name, template):
        """Raises ValueError with a message for the user when the switch cannot be made."""
        templates = load_templates()
        with self.lock:
            entry = self.entries.get(name)
            if entry is None:
                raise ValueError("\"%s\" is not being monitored." % name)
            new = templates.get(template)
            if new is not None and not new["error"] and new["kind"] != getattr(self.monitors[name], "kind", None):
                raise ValueError("That template is for a different kind of target.")
            changed = dict(entry, template=template)
            monitor = build_monitor(changed, templates, self.overrides)   # validates before anything is touched
            self.monitors[name].stop()
            self.entries[name], self.monitors[name] = changed, monitor      # same keys: the order is kept
            self._save()

    def remove(self, name):
        with self.lock:
            monitor = self.monitors.pop(name, None)
            if monitor:
                monitor.stop()
                self.entries.pop(name, None)
                self._save()
            return monitor is not None

    def get(self, name):
        with self.lock:
            return self.monitors.get(name)

    def state(self):
        with self.lock:
            monitors = list(self.monitors.values())
        templates = sorted(load_templates().values(), key=lambda t: (t["order"], t["id"]))
        states = [m.state() for m in monitors]
        for st in states:
            # Offer the template made for the scheduler this machine turned out to have.
            found = (st.get("latest") or {}).get("sched_unused")
            fits = [t for t in templates if found and not t["error"] and t["kind"] == "ssh"
                    and t["options"].get("scheduler") == found]
            fits.sort(key=lambda t: t["id"] != found)
            st["suggest"] = {"template": fits[0]["id"], "label": fits[0]["label"], "scheduler": found} if fits else None
        return {"now": time.time(), "available": ssh_config_hosts(),
                "templates": [{k: t[k] for k in ("id", "label", "description", "kind", "target", "error")}
                              for t in templates],
                "servers": states}


def ssh_config_hosts():
    """Named hosts from ~/.ssh/config, offered as suggestions in the dashboard."""
    hosts = []
    try:
        text = (Path.home() / ".ssh" / "config").read_text(errors="replace")
    except OSError:
        return hosts
    for line in text.splitlines():
        parts = line.strip().split()
        if len(parts) > 1 and parts[0].lower() == "host":
            for name in parts[1:]:
                if HOST_RE.match(name) and "@" not in name and name not in hosts:
                    hosts.append(name)
    return hosts


# ---------------------------------------------------------- dashboard ------

class Handler(BaseHTTPRequestHandler):
    registry = None
    allowed_hosts = ()

    def log_message(self, *args):
        pass

    def _send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _local_only(self, writing=False):
        """This server can start SSH connections and web requests, so refuse anything that
        is not the dashboard itself: other sites (Origin) and DNS-rebinding (Host)."""
        if self.headers.get("Host", "") not in self.allowed_hosts:
            self._send(403, {"error": "forbidden"})
            return False
        origin = self.headers.get("Origin")
        if writing and origin and origin not in ["http://" + h for h in self.allowed_hosts]:
            self._send(403, {"error": "forbidden"})
            return False
        return True

    def do_GET(self):
        if not self._local_only():
            return
        path = urlparse(self.path).path
        if path in ("/", "/index.html"):
            self._send(200, (ROOT / "static" / "index.html").read_bytes(), "text/html; charset=utf-8")
        elif path == "/api/state":
            self._send(200, self.registry.state())
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self):
        if not self._local_only(writing=True):
            return
        path = urlparse(self.path).path
        if path == "/api/servers":
            try:
                length = min(int(self.headers.get("Content-Length", 0)), 4096)
                body = json.loads(self.rfile.read(length) or b"{}")
                self.registry.add(str(body.get("template", "")), body.get("target"), body.get("name"))
            except (ValueError, AttributeError) as exc:
                self._send(400, {"error": str(exc) if isinstance(exc, ValueError) and str(exc) else "Bad request."})
                return
            self._send(200, {"ok": True})
            return
        match = re.match(r"^/api/servers/([^/]+)/template$", path)
        if match:
            try:
                length = min(int(self.headers.get("Content-Length", 0)), 4096)
                body = json.loads(self.rfile.read(length) or b"{}")
                self.registry.change_template(unquote(match.group(1)), str(body.get("template", "")))
            except (ValueError, AttributeError) as exc:
                self._send(400, {"error": str(exc) if isinstance(exc, ValueError) and str(exc) else "Bad request."})
                return
            self._send(200, {"ok": True})
            return
        match = re.match(r"^/api/servers/([^/]+)/(retry|check-gpus)$", path)
        monitor = self.registry.get(unquote(match.group(1))) if match else None
        if monitor:
            if match.group(2) == "retry":
                monitor.retry()
            elif hasattr(monitor, "check_gpus"):
                monitor.check_gpus()
            self._send(200, {"ok": True})
        else:
            self._send(404, {"error": "not found"})

    def do_DELETE(self):
        if not self._local_only(writing=True):
            return
        match = re.match(r"^/api/servers/([^/]+)$", urlparse(self.path).path)
        if match and self.registry.remove(unquote(match.group(1))):
            self._send(200, {"ok": True})
        else:
            self._send(404, {"error": "not found"})


# ------------------------------------------------------------ iOS app ------

class AppHandler(Handler):
    """The port the iOS app talks to (--listen). Every request must carry the access token,
    whoever sends it: this port may sit behind a forwarder, where the peer address says
    nothing. The app may read the state and ask for a retry or a card reading. Adding,
    removing and switching templates stay on the dashboard, which this port does not serve."""
    token = ""

    def _local_only(self, writing=False):
        given = self.headers.get("Authorization", "")
        if not given.startswith("Bearer "):
            self._send(401, {"error": "This needs the access token."})
            return False
        if not self.token or not hmac.compare_digest(given[7:].strip().encode(), self.token.encode()):
            self._send(401, {"error": "Wrong access token."})
            return False
        path = urlparse(self.path).path
        if not ((self.command == "GET" and path == "/api/state") or
                (self.command == "POST" and re.match(r"^/api/servers/[^/]+/(retry|check-gpus)$", path))):
            self._send(403, {"error": "Not available to the app. Do this on the dashboard."})
            return False
        return True


class AppServer(ThreadingHTTPServer):
    daemon_threads = True


def load_token(path):
    """The app's access token: made once, kept in a file only this user can read."""
    try:
        token = path.read_text().strip()
    except OSError:
        token = ""
    if len(token) < 24:
        token = secrets.token_urlsafe(24)
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
            f.write(token + "\n")
        os.chmod(path, 0o600)
    return token


def reachable_address(listen):
    """The address to type into the app. For "every interface" that is this machine's
    address on the default route, found without sending anything."""
    if listen not in ("0.0.0.0", "::"):
        return listen
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("192.0.2.1", 9))
            return probe.getsockname()[0]
    except OSError:
        return socket.gethostname()


def main():
    global SSH_BIN
    ap = argparse.ArgumentParser(description="Monitor servers over SSH and websites over HTTP.")
    ap.add_argument("servers", nargs="*", metavar="TEMPLATE=TARGET",
                    help="start monitoring these as well, e.g. slurm=mycluster website=https://example.com "
                         "(a bare host uses the ssh template)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--interval", type=float, default=None, help="override every template's interval (seconds)")
    ap.add_argument("--config", type=Path, default=ROOT / "config.json", help="where the server list is saved")
    ap.add_argument("--ssh", default="ssh", help="ssh executable to use")
    ap.add_argument("--listen", metavar="ADDRESS", default=None,
                    help="also serve the iOS app on this address, e.g. this machine's Tailscale address, "
                         "or 0.0.0.0 for every network it is on. The app has to send an access token")
    ap.add_argument("--app-port", type=int, default=None, help="port for the iOS app (default: --port plus 1)")
    ap.add_argument("--token-file", type=Path, default=ROOT / "remote-token",
                    help="where the app's access token is kept")
    args = ap.parse_args()
    SSH_BIN = args.ssh

    registry = Registry(args.config, {"interval": args.interval} if args.interval else None)
    for item in args.servers:
        template, sep, target = item.partition("=")
        if not sep:
            template, target = "ssh", item
        try:
            registry.add(template, target)
        except ValueError as exc:
            print("Skipped %s: %s" % (item, exc), flush=True)

    Handler.registry = registry
    Handler.allowed_hosts = ("127.0.0.1:%d" % args.port, "localhost:%d" % args.port)
    try:
        server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    except OSError as exc:
        sys.exit("Cannot start on port %d: %s.\nIs the monitor already running? Stop that one first "
                 "(Ctrl+C where it runs), or start this one on another port with --port." % (args.port, exc))
    server.daemon_threads = True
    print("Server Monitor running at http://127.0.0.1:%d  (Ctrl+C to stop)" % args.port, flush=True)
    if args.listen:
        app_port = args.app_port or args.port + 1
        AppHandler.token = load_token(args.token_file)
        if ":" in args.listen:
            AppServer.address_family = socket.AF_INET6
        try:
            app_server = AppServer((args.listen, app_port), AppHandler)
        except OSError as exc:
            sys.exit("Cannot serve the iOS app on %s port %d: %s" % (args.listen, app_port, exc))
        threading.Thread(target=app_server.serve_forever, daemon=True, name="app").start()
        where = reachable_address(args.listen)
        print("Serving the iOS app. Enter in the app:\n"
              "  Address  http://%s:%d\n"
              "  Token    %s   (kept in %s)" % ("[%s]" % where if ":" in where else where, app_port,
                                                AppHandler.token, args.token_file), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print()


if __name__ == "__main__":
    main()

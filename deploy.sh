#!/bin/bash
# ============================================================
# 消息雷达 · 小服务器一键部署
#
# 用在哪：一台刚装好的 Ubuntu 20.04 / 22.04 / 24.04
#         （Vultr 东京、Oracle 大阪/新加坡、其他任何境外机器都行）
#
# 怎么用：把这段整个复制，粘到服务器的终端里回车，等它跑完。
#        不需要改任何东西，不需要 token —— 仓库是公开的，直接拉。
#
# 它做完四件事：
#   1. 装 python3 和 git
#   2. 把雷达代码拉到 /opt/radar
#   3. 建一个 systemd 定时器，每 2 分钟跑一轮（开机自启、永久常驻）
#   4. 立刻跑第一轮，把日志吐给你看
#
# 以后再改代码：cd /opt/radar && git pull && systemctl restart radar.timer
# 看运行记录：  journalctl -u radar -n 50 --no-pager
# 停掉它：      systemctl disable --now radar.timer
# ============================================================

set -e

BARK_KEY="${BARK_KEY:-Mc5FQZHtbKc63AE2j9nCcD}"
REPO="${REPO:-https://github.com/liomaoxiao/radar.git}"
DIR="${DIR:-/opt/radar}"

echo "=============================="
echo " 消息雷达 · 部署开始"
echo "=============================="

# ---------- 1. 装依赖 ----------
echo "[1/4] 安装 python3 / git / curl ..."
export DEBIAN_FRONTEND=noninteractive
if command -v apt-get >/dev/null 2>&1; then
    apt-get update -qq
    apt-get install -y -qq python3 git curl ca-certificates
elif command -v dnf >/dev/null 2>&1; then
    dnf install -y -q python3 git curl ca-certificates
elif command -v yum >/dev/null 2>&1; then
    yum install -y -q python3 git curl ca-certificates
fi
python3 --version

# ---------- 2. 取代码 ----------
echo "[2/4] 拉取代码到 $DIR ..."
if [ -d "$DIR/.git" ]; then
    cd "$DIR" && git pull --ff-only
else
    mkdir -p "$(dirname "$DIR")"
    git clone --depth 1 "$REPO" "$DIR"
    cd "$DIR"
fi

# 清掉从别处带来的旧状态，避免把 GitHub 上那份当成自己用过
rm -f "$DIR/state.json" "$DIR/run.log"

# ---------- 3. 建定时器 ----------
echo "[3/4] 配置 systemd 定时器（每 2 分钟一轮）..."
cat > /etc/systemd/system/radar.service <<EOF
[Unit]
Description=消息雷达 单轮抓取
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
WorkingDirectory=$DIR
Environment=PYTHONIOENCODING=utf-8
Environment=BARK_KEY=$BARK_KEY
Environment=RADAR_PROXY=
TimeoutStartSec=300
ExecStart=/usr/bin/python3 -u gh_radar.py
EOF

cat > /etc/systemd/system/radar.timer <<EOF
[Unit]
Description=消息雷达 每 2 分钟

[Timer]
OnBootSec=30s
OnUnitActiveSec=2min
AccuracySec=5s
Unit=radar.service

[Install]
WantedBy=timers.target
EOF

systemctl daemon-reload
systemctl enable --now radar.timer >/dev/null 2>&1

# ---------- 4. 先跑一轮看看 ----------
echo "[4/4] 跑第一轮（能看出网络通不通）..."
sleep 3
systemctl start radar.service || true
sleep 8

echo
echo "----- 最近日志 -----"
journalctl -u radar -n 30 --no-pager || true

echo
echo "=============================="
echo " 部署完成"
echo "=============================="
echo "定时器状态："
systemctl is-active radar.timer
systemctl list-timers radar.timer --no-pager | head -3
echo
echo "之后每 2 分钟自动跑一轮，服务器重启也会自己起来。"
echo "看日志： journalctl -u radar -n 50 --no-pager"
echo "改代码后： cd $DIR && git pull && systemctl restart radar.timer"

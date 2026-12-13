#!/data/data/com.termux/files/usr/bin/bash
# Stop only the Asanagi gateway, by exact PID from /proc (no broad pkill).
exec bash /data/data/com.termux/files/home/.opencode-proxy/gateway-launch.sh stop
